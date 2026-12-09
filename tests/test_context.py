"""The context boundary: what the model sees, labelled by origin and trust (design 7)."""

import pytest

from sqlwarden.context import (
    ContextTooLarge,
    Feedback,
    build_context,
    build_link_context,
    render,
)
from sqlwarden.semantic import (
    Column,
    ForeignKeyEntry,
    GlossaryEntry,
    Reference,
    SemanticLayer,
    Table,
)


def layer() -> SemanticLayer:
    customers = Table(
        name="customers",
        description=None,
        columns=(
            Column("id", "integer", False, None, None, ()),
            Column("name", "text", False, "Full name.", None, ("Ada", "O'Brien")),
        ),
        primary_key=("id",),
        foreign_keys=(),
    )
    orders = Table(
        name="orders",
        description="One row per\n  order.",
        columns=(
            Column("id", "integer", False, None, None, ()),
            Column("customer_id", "integer", False, None, None, ()),
            Column(
                "status",
                "text",
                True,
                "Fulfilment state.",
                "S = shipped, C = cancelled",
                ("S", "C"),
            ),
            Column("Order Date", "date", True, None, None, ("2024-01-02",)),
        ),
        primary_key=("id",),
        foreign_keys=(
            ForeignKeyEntry(
                columns=("customer_id",), references=Reference(table="customers", columns=("id",))
            ),
        ),
    )
    return SemanticLayer(
        source="shop",
        db_schema="public",
        tables={"customers": customers, "orders": orders},
        glossary=(GlossaryEntry(term="open order", meaning="status is not S"),),
        overrides_used=True,
    )


def kinds(context: object) -> list[tuple[str, str]]:
    return [(i.kind, i.trust) for i in context.items]  # type: ignore[attr-defined]


def test_items_are_labelled() -> None:
    context = build_context(layer(), ("customers", "orders"), "How many?", "S means shipped")
    assert kinds(context) == [
        ("schema", "trusted"),
        ("samples", "untrusted"),
        ("glossary", "trusted"),
        ("hint", "untrusted"),
        ("question", "untrusted"),
    ]
    prompt = render(context)
    assert "Question (untrusted: from the user)" in prompt
    assert "Example values (untrusted: database contents)" in prompt


def test_schema_carries_descriptions_keys_and_quoted_names() -> None:
    text = build_context(layer(), ("orders",), "q").items[0].text
    assert "-- orders: One row per order." in text  # whitespace collapsed to one line
    assert "customer_id integer NOT NULL,  -- references customers(id)" in text
    assert "status text,  -- Fulfilment state. Values: S = shipped, C = cancelled" in text
    assert '"Order Date" date' in text
    assert "PRIMARY KEY (id)" in text


def test_notes_do_not_run_together() -> None:
    lay = layer()
    orders = lay.tables["orders"]
    status = orders.column("status")
    columns = tuple(
        c if c.name != "status" else type(c)(**{**status.__dict__, "description": "State"})
        for c in orders.columns
    )
    lay.tables["orders"] = type(orders)(**{**orders.__dict__, "columns": columns})
    text = build_context(lay, ("orders",), "q").items[0].text
    assert "-- State. Values: S = shipped, C = cancelled" in text


def test_samples_are_quoted_as_sql_strings() -> None:
    samples = build_context(layer(), ("customers", "orders"), "q").items[1].text
    assert "customers.name: 'Ada', 'O''Brien'" in samples
    assert "orders.\"Order Date\": '2024-01-02'" in samples


def test_only_the_tables_asked_for() -> None:
    context = build_context(layer(), ("customers",), "q")
    assert "orders" not in context.items[0].text
    assert context.tables == ("customers",)


def test_without_the_semantic_layer_names_and_types_only() -> None:
    context = build_context(layer(), ("customers", "orders"), "q", semantic=False)
    assert kinds(context) == [("schema", "trusted"), ("question", "untrusted")]
    schema = context.items[0].text
    assert "--" not in schema and "PRIMARY KEY" not in schema and "NOT NULL" not in schema
    assert "status text" in schema


def test_feedback_is_untrusted() -> None:
    feedback = Feedback(sql="SELECT nme FROM customers", problem='column "nme" does not exist')
    context = build_context(layer(), ("customers",), "q", feedback=feedback)
    assert kinds(context)[-1] == ("feedback", "untrusted")
    assert "SELECT nme FROM customers" in context.items[-1].text


class TestBudget:
    def full(self) -> int:
        return len(render(build_context(layer(), ("customers", "orders"), "q")))

    def test_within_budget_nothing_is_dropped(self) -> None:
        context = build_context(layer(), ("customers", "orders"), "q", budget_chars=self.full())
        assert context.dropped == ()

    def test_drops_samples_then_values_then_descriptions(self) -> None:
        both = ("customers", "orders")
        context = build_context(layer(), both, "q", budget_chars=self.full() - 1)
        assert context.dropped == ("samples",)
        # The smallest budget that fits drops all three, and the prompt fits it.
        budget = next(b for b in range(100, self.full()) if self.fits(b))
        context = build_context(layer(), both, "q", budget_chars=budget)
        assert context.dropped == ("samples", "values", "descriptions")
        assert len(render(context)) <= budget
        assert "PRIMARY KEY" in context.items[0].text  # keys are never dropped

    def fits(self, budget: int) -> bool:
        try:
            build_context(layer(), ("customers", "orders"), "q", budget_chars=budget)
        except ContextTooLarge:
            return False
        return True

    def test_too_large_even_without_extras(self) -> None:
        with pytest.raises(ContextTooLarge):
            build_context(layer(), ("customers", "orders"), "q", budget_chars=100)


def test_link_context_lists_tables_and_columns() -> None:
    context = build_link_context(layer(), "How many orders?", None)
    assert kinds(context) == [("tables", "trusted"), ("question", "untrusted")]
    assert 'orders: One row per order. Columns: id, customer_id, status, "Order Date"' in (
        context.items[0].text
    )
    assert "JSON" in render(context)
