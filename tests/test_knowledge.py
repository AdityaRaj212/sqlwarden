"""Business knowledge: the file format and keyword search (ADR 0032, design-v2 3)."""

from pathlib import Path

import pytest

from sqlwarden.knowledge import (
    MAX_ENTRY_CHARS,
    Entry,
    KeywordIndex,
    KnowledgeError,
    by_meaning,
    entry_text,
    knowledge_path,
    load_knowledge,
    parse_knowledge,
    rrf,
    words,
)

FILE = """\
# Bookshop knowledge

## Active customer
A customer with at least one order in the last 90 days.

## Net revenue
Order total minus refunds. Excludes tax.
Counted when the order ships.
"""


def test_each_level_two_heading_starts_an_entry() -> None:
    entries = parse_knowledge(FILE, "bookshop.knowledge.md")
    assert entries == (
        Entry("Active customer", "A customer with at least one order in the last 90 days."),
        Entry(
            "Net revenue",
            "Order total minus refunds. Excludes tax.\nCounted when the order ships.",
        ),
    )


def test_a_missing_file_means_no_knowledge(tmp_path: Path) -> None:
    assert load_knowledge(tmp_path, "bookshop") == ()


def test_the_file_is_named_after_its_source(tmp_path: Path) -> None:
    knowledge_path(tmp_path, "bookshop").write_text(FILE)
    assert [e.heading for e in load_knowledge(tmp_path, "bookshop")] == [
        "Active customer",
        "Net revenue",
    ]
    assert load_knowledge(tmp_path, "shop") == ()  # another source never reads it (S20)


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("Some text before any heading\n## A\nb\n", "line 1"),
        ("## \nbody\n", "line 1"),
        ("## Empty\n\n## Next\ntext\n", "'Empty'"),
        ("## Twice\na\n## Twice\nb\n", "'Twice'"),
        ("## Long\n" + "x" * MAX_ENTRY_CHARS + "\n", "'Long'"),
    ],
)
def test_a_malformed_file_is_refused_with_the_place(text: str, names: str) -> None:
    with pytest.raises(KnowledgeError, match=names):
        parse_knowledge(text, "bookshop.knowledge.md")


def test_an_entry_of_exactly_the_limit_is_accepted() -> None:
    heading = "Limit"
    body = "y" * (MAX_ENTRY_CHARS - len(heading))
    assert parse_knowledge(f"## {heading}\n{body}\n", "f")[0].text == body


def test_words_are_lowercase_without_stop_words_or_plural_s() -> None:
    assert words("What is the NET revenue of the customers?") == ["net", "revenue", "customer"]
    assert words("class address bus") == ["class", "address", "bus"]  # -ss and short words kept


def test_keyword_search_ranks_entries_sharing_rare_words_first() -> None:
    entries = parse_knowledge(FILE, "f")
    # "net" and "revenue" in one entry beat "last" ("in the last 90 days") in the other.
    found = KeywordIndex(entries).search("What was the net revenue last month?", 3)
    assert [e.heading for e in found] == ["Net revenue", "Active customer"]


def test_an_entry_sharing_no_meaningful_word_is_never_returned() -> None:
    entries = parse_knowledge(FILE, "f")
    assert KeywordIndex(entries).search("How many authors are there?", 5) == ()
    assert KeywordIndex(entries).search("What is the?", 5) == ()  # stop words only


def test_search_returns_at_most_k_entries_best_first() -> None:
    entries = tuple(Entry(f"E{i}", "order " * i + "filler") for i in range(1, 6))
    found = KeywordIndex(entries).search("order", 3)
    assert [e.heading for e in found] == ["E5", "E4", "E3"]


def test_equal_scores_keep_the_file_order() -> None:
    entries = (Entry("First", "refund policy"), Entry("Second", "refund policy"))
    assert [e.heading for e in KeywordIndex(entries).search("refund", 2)] == ["First", "Second"]


def test_the_heading_counts_as_text_of_the_entry() -> None:
    entries = (Entry("Churn", "Customers who left."), Entry("Other", "Unrelated words."))
    assert [e.heading for e in KeywordIndex(entries).search("churn rate", 5)] == ["Churn"]


def test_an_empty_knowledge_base_finds_nothing() -> None:
    assert KeywordIndex(()).search("anything", 3) == ()


def test_ranking_lists_entries_sharing_a_word_best_first() -> None:
    entries = parse_knowledge(
        "## Refund\nMoney returned.\n## Revenue\nRefund rules for revenue.\n## Other\nNothing.",
        "x",
    )
    assert KeywordIndex(entries).ranking("revenue refund") == [1, 0]


def test_by_meaning_orders_every_entry_by_cosine_similarity() -> None:
    assert by_meaning([1.0, 0.0], [[0.0, 1.0], [1.0, 0.1], [1.0, 1.0]]) == [1, 2, 0]


def test_rrf_adds_one_over_sixty_plus_rank_and_keeps_ties_in_file_order() -> None:
    assert rrf([2, 0], [0, 1, 2]) == [0, 2, 1]  # 0: 1/62 + 1/61; 2: 1/61 + 1/63
    assert rrf([1], [0]) == [0, 1]


def test_an_entry_is_embedded_as_its_heading_and_text() -> None:
    assert entry_text(Entry("Net revenue", "Total minus refunds.")) == (
        "Net revenue\nTotal minus refunds."
    )
