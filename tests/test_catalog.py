"""Reading the catalog and sample values with the data source's own role (M4)."""

from collections.abc import Iterator

import psycopg
import pytest

from sqlwarden import catalog
from sqlwarden.catalog import ForeignKey
from sqlwarden.config import Limits
from sqlwarden.executor import connect
from sqlwarden.schema_info import SchemaError
from tests.conftest import TEST_SCHEMA

pytestmark = pytest.mark.db


@pytest.fixture
def conn(reader_dsn: str) -> Iterator[psycopg.Connection]:
    with connect(reader_dsn) as c:
        yield c


def test_tables_columns_and_comments(conn: psycopg.Connection) -> None:
    tables = catalog.read_tables(conn, TEST_SCHEMA, ("orders", "customers"))
    assert list(tables) == ["orders", "customers"]  # in the order asked for
    orders = tables["orders"]
    assert [(c.name, c.type, c.nullable) for c in orders.columns] == [
        ("id", "integer", False),
        ("customer_id", "integer", False),
        ("status", "text", True),
        ("note", "text", True),
    ]
    assert orders.columns[2].comment == "Fulfilment state."
    assert orders.primary_key == ("id",)


def test_foreign_keys_within_the_tables_asked_for(conn: psycopg.Connection) -> None:
    keys = catalog.read_foreign_keys(conn, TEST_SCHEMA, ("orders", "customers"))
    assert keys == [ForeignKey("orders", ("customer_id",), "customers", ("id",))]
    # A key to a table outside the list is not reported: it could not be joined anyway.
    assert catalog.read_foreign_keys(conn, TEST_SCHEMA, ("orders",)) == []


def test_tables_the_role_cannot_read_are_an_error(conn: psycopg.Connection) -> None:
    with pytest.raises(SchemaError, match="secrets"):
        catalog.read_tables(conn, TEST_SCHEMA, ("items", "secrets"))


def test_sample_values_are_distinct_short_text(conn: psycopg.Connection) -> None:
    samples = catalog.sample_values(conn, TEST_SCHEMA, "orders", "status", Limits())
    assert samples == ("shipped", "cancelled")
    assert catalog.sample_values(conn, TEST_SCHEMA, "orders", "note", Limits()) == ("gift",)
    long = catalog.sample_values(conn, TEST_SCHEMA, "big", "label", Limits(), count=1, chars=8)
    assert len(long) == 1 and len(long[0]) == 8 + 1 and long[0].endswith("…")


def test_sample_names_are_quoted(conn: psycopg.Connection) -> None:
    # A column name is never pasted into SQL as text: this is one odd name, not SQL.
    with pytest.raises(SchemaError, match="sampling"):
        catalog.sample_values(conn, TEST_SCHEMA, "orders", 'status" FROM secrets --', Limits())


def test_the_plain_schema_of_the_baseline(conn: psycopg.Connection) -> None:
    rows = catalog.information_schema_columns(conn, TEST_SCHEMA, ("items", "orders"))
    assert rows[:2] == [("items", "id", "integer"), ("items", "name", "text")]
