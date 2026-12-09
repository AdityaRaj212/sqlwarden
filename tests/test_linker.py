"""Schema linking: read the model's table list, connect it through keys, or fall back."""

import pytest

from sqlwarden.linker import link
from sqlwarden.semantic import Column, ForeignKeyEntry, Reference, SemanticLayer, Table


def table(name: str, *refs: str) -> Table:
    keys = tuple(
        ForeignKeyEntry(columns=(f"{r}_id",), references=Reference(table=r, columns=("id",)))
        for r in refs
    )
    columns = (
        Column("id", "integer", False, None, None, ()),
        *(Column(f"{r}_id", "integer", False, None, None, ()) for r in refs),
    )
    return Table(name, None, columns, ("id",), keys)


# customers <- orders -> (order_items) -> products; suppliers <- products; notes alone
LAYER = SemanticLayer(
    source="shop",
    db_schema="public",
    tables={
        "customers": table("customers"),
        "orders": table("orders", "customers"),
        "order_items": table("order_items", "orders", "products"),
        "products": table("products", "suppliers"),
        "suppliers": table("suppliers"),
        "notes": table("notes"),
        "Player_Attributes": table("Player_Attributes"),
    },
    glossary=(),
    overrides_used=False,
)
ALL = tuple(LAYER.tables)


@pytest.mark.parametrize(
    "reply",
    [
        '["orders", "customers"]',
        '```json\n["customers", "orders"]\n```',
        'The tables are: ["orders", "customers"].',
        '{"tables": ["orders", "customers"]}',  # the first array is read, wherever it is
    ],
)
def test_reads_a_json_list(reply: str) -> None:
    result = link(reply, LAYER)
    assert result.fallback is None
    assert result.chosen == ("customers", "orders")  # in the layer's order
    assert result.tables == ("customers", "orders")
    assert result.added == ()


def test_names_match_without_case() -> None:
    assert link('["player_attributes"]', LAYER).tables == ("Player_Attributes",)


def test_connects_chosen_tables_through_keys() -> None:
    result = link('["customers", "products"]', LAYER)
    assert result.added == ("orders", "order_items")
    assert result.tables == ("customers", "orders", "order_items", "products")


def test_tables_with_no_path_are_kept_as_chosen() -> None:
    result = link('["customers", "notes"]', LAYER)
    assert (result.tables, result.added) == (("customers", "notes"), ())


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        ("[]", "empty"),
        ('["orders", "invoices"]', "unknown_tables"),
        ("orders and customers", "unreadable"),
        ('["orders", 3]', "unreadable"),
    ],
)
def test_falls_back_to_the_whole_schema(reply: str, reason: str) -> None:
    result = link(reply, LAYER)
    assert result.fallback == reason
    assert result.tables == ALL
