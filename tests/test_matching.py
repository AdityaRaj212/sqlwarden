"""Matching question words to stored values (ADR 0019), with no database."""

from collections.abc import Mapping

from sqlwarden.matching import PER_COLUMN, PER_QUESTION, Match, match_values
from sqlwarden.semantic import Column, SemanticLayer, Table

type Values = Mapping[str, Mapping[str, tuple[str, ...]]]


def layer(values: Values) -> SemanticLayer:
    tables = {
        name: Table(
            name,
            None,
            tuple(Column(c, "text", True, None, None, ()) for c in columns),
            (),
            (),
        )
        for name, columns in values.items()
    }
    return SemanticLayer("s", "public", tables, (), False, {t: dict(c) for t, c in values.items()})


def found(values: Values, question: str, hint: str | None = None) -> tuple[Match, ...]:
    return match_values(layer(values), tuple(values), question, hint)


def test_exact_ignoring_case() -> None:
    result = found({"cards": {"format": ("commander", "legacy")}}, "Cards legal in Commander?")
    assert result == (Match("cards", "format", "commander", True),)


def test_phrases_of_several_words() -> None:
    result = found({"schools": {"county": ("Los Angeles", "Alameda")}}, "schools in los angeles")
    assert [m.value for m in result] == ["Los Angeles"]


def test_quoted_text_in_the_hint_is_matched_exactly() -> None:
    sexes = {"patient": {"sex": ("F", "M")}}
    assert found(sexes, "How many female patients?") == ()  # by spelling, not meaning
    result = found(sexes, "How many female patients?", "female refers to sex = 'F'")
    assert result == (Match("patient", "sex", "F", True),)


def test_close_spellings() -> None:
    result = found({"orders": {"status": ("shipped", "cancelled")}}, "how many were shiped")
    assert result == (Match("orders", "status", "shipped", False),)


def test_short_words_are_not_matched_by_spelling() -> None:
    assert found({"pets": {"kind": ("cats",)}}, "the cat") == ()


def test_stopwords_alone_do_not_match() -> None:
    assert found({"t": {"c": ("the", "of")}}, "the name of the club") == ()


def test_only_the_tables_given() -> None:
    lay = layer({"a": {"x": ("red",)}, "b": {"y": ("red",)}})
    assert [m.table for m in match_values(lay, ("b",), "red", None)] == ["b"]


def test_limits_per_column_and_per_question() -> None:
    words = tuple(f"word{i}" for i in range(30))
    question = " ".join(words)
    one_column = found({"t": {"c": words}}, question)
    assert len(one_column) == PER_COLUMN and all(m.exact for m in one_column)
    many = {"t": {f"c{i}": words for i in range(10)}}
    assert len(found(many, question)) == PER_QUESTION


def test_exact_matches_come_first() -> None:
    result = found({"t": {"a": ("shipped",), "b": ("legacy",)}}, "legacy shiped")
    assert [(m.value, m.exact) for m in result] == [("legacy", True), ("shipped", False)]


def test_numbers_match_only_exactly() -> None:
    values = {"lab": {"rf": ("189", "1989")}}
    assert found(values, "born in 1989") == (Match("lab", "rf", "1989", True),)
    assert found({"lab": {"rf": ("189",)}}, "born in 1989") == ()
