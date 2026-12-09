"""The semantic layer: generated files, override files, loading and validation (M4)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
import yaml  # type: ignore[import-untyped]

from sqlwarden.config import DataSourceConfig
from sqlwarden.executor import connect
from sqlwarden.semantic import (
    SemanticError,
    check_catalog,
    files_sha256,
    generate,
    generated_path,
    load_layer,
    overrides_path,
    write_generated,
)
from tests.conftest import TEST_SCHEMA

TABLES = ("customers", "orders")


def source(**fields: Any) -> DataSourceConfig:
    return DataSourceConfig.model_validate(
        {
            "name": "shop",
            "dsn_env": "UNUSED",
            "schema": TEST_SCHEMA,
            "tables": TABLES,
            "data_policy": "public",
            **fields,
        }
    )


def generated_text(**overrides: Any) -> str:
    """A generated file, as init writes it, without a database."""
    data: dict[str, Any] = {
        "source": "shop",
        "schema": TEST_SCHEMA,
        "samples": True,
        "tables": [
            {
                "name": "customers",
                "primary_key": ["id"],
                "columns": [
                    {"name": "id", "type": "integer", "nullable": False},
                    {"name": "name", "type": "text", "nullable": False, "samples": ["Ada"]},
                ],
            },
            {
                "name": "orders",
                "primary_key": ["id"],
                "columns": [
                    {"name": "id", "type": "integer", "nullable": False},
                    {"name": "customer_id", "type": "integer", "nullable": False},
                    {"name": "status", "type": "text", "nullable": True, "samples": ["shipped"]},
                ],
                "foreign_keys": [
                    {
                        "columns": ["customer_id"],
                        "references": {"table": "customers", "columns": ["id"]},
                    }
                ],
            },
        ],
    }
    data.update(overrides)
    return str(yaml.safe_dump(data, sort_keys=False))


@pytest.fixture
def semantic_dir(tmp_path: Path) -> Path:
    (tmp_path / "shop.generated.yaml").write_text(generated_text())
    return tmp_path


class TestLoad:
    def test_generated_only(self, semantic_dir: Path) -> None:
        layer = load_layer(semantic_dir, source(), samples_allowed=True)
        assert list(layer.tables) == ["customers", "orders"]
        orders = layer.tables["orders"]
        assert orders.primary_key == ("id",)
        assert orders.column("status").samples == ("shipped",)
        assert orders.foreign_keys[0].references.table == "customers"
        assert not layer.overrides_used

    def test_overrides_are_merged(self, semantic_dir: Path) -> None:
        overrides_path(semantic_dir, "shop").write_text(
            "tables:\n"
            "  - name: orders\n"
            "    description: One row per order.\n"
            "    columns:\n"
            "      - name: status\n"
            "        description: Fulfilment state.\n"
            "        values: shipped or cancelled\n"
            "glossary:\n"
            "  - term: open order\n"
            "    meaning: an order whose status is not shipped\n"
        )
        layer = load_layer(semantic_dir, source(), samples_allowed=True)
        orders = layer.tables["orders"]
        assert orders.description == "One row per order."
        status = orders.column("status")
        assert (status.description, status.values) == ("Fulfilment state.", "shipped or cancelled")
        assert layer.glossary[0].term == "open order"
        assert layer.overrides_used

    def test_samples_are_dropped_when_not_allowed(self, semantic_dir: Path) -> None:
        layer = load_layer(semantic_dir, source(), samples_allowed=False)
        assert all(c.samples == () for t in layer.tables.values() for c in t.columns)

    def test_missing_generated_file_disables_the_source(self, tmp_path: Path) -> None:
        with pytest.raises(SemanticError, match="sqlwarden init"):
            load_layer(tmp_path, source(), samples_allowed=True)

    @pytest.mark.parametrize(
        ("config", "message"),
        [
            ({"tables": ("customers",)}, "orders"),  # a table the config does not list
            ({"tables": ("customers", "orders", "items")}, "items"),  # one not described
            ({"schema": "other"}, "schema"),
            ({"exclude_columns": ("orders.status",)}, "orders.status"),
        ],
    )
    def test_files_must_match_the_configuration(
        self, semantic_dir: Path, config: dict[str, Any], message: str
    ) -> None:
        with pytest.raises(SemanticError, match=message):
            load_layer(semantic_dir, source(**config), samples_allowed=True)

    @pytest.mark.parametrize(
        ("overrides", "message"),
        [
            ("tables:\n  - name: payments\n", "payments"),
            ("tables:\n  - name: orders\n    columns:\n      - name: total\n", "total"),
            (
                "tables:\n  - name: orders\n    foreign_keys:\n      - columns: [status]\n"
                "        references: {table: customers, columns: [nickname]}\n",
                "nickname",
            ),
            ("tables:\n  - name: orders\n    colour: red\n", "colour"),
        ],
    )
    def test_overrides_may_only_describe_what_exists(
        self, semantic_dir: Path, overrides: str, message: str
    ) -> None:
        overrides_path(semantic_dir, "shop").write_text(overrides)
        with pytest.raises(SemanticError, match=message):
            load_layer(semantic_dir, source(), samples_allowed=True)

    def test_hash_covers_both_files(self, semantic_dir: Path) -> None:
        first = files_sha256(semantic_dir, "shop")
        overrides_path(semantic_dir, "shop").write_text("glossary: []\n")
        assert files_sha256(semantic_dir, "shop") != first


@pytest.mark.db
class TestGenerate:
    @pytest.fixture
    def conn(self, reader_dsn: str) -> Iterator[psycopg.Connection]:
        with connect(reader_dsn) as c:
            yield c

    def test_reads_columns_keys_comments_and_samples(self, conn: psycopg.Connection) -> None:
        file = generate(conn, source(), samples=True)
        orders = next(t for t in file.tables if t.name == "orders")
        assert [c.name for c in orders.columns] == ["id", "customer_id", "status", "note"]
        status = orders.columns[2]
        assert (status.type, status.description) == ("text", "Fulfilment state.")
        assert status.samples == ("shipped", "cancelled")
        # Key columns are not sampled: their values say nothing about meaning.
        assert orders.columns[0].samples == () and orders.columns[1].samples == ()
        assert orders.foreign_keys[0].references.table == "customers"

    def test_excluded_columns_are_neither_described_nor_sampled(
        self, conn: psycopg.Connection
    ) -> None:
        file = generate(conn, source(exclude_columns=("orders.note",)), samples=True)
        orders = next(t for t in file.tables if t.name == "orders")
        assert "note" not in [c.name for c in orders.columns]

    def test_no_samples(self, conn: psycopg.Connection) -> None:
        file = generate(conn, source(), samples=False)
        assert not file.samples
        assert all(c.samples == () for t in file.tables for c in t.columns)

    def test_regenerating_keeps_the_overrides_file(
        self, conn: psycopg.Connection, tmp_path: Path
    ) -> None:
        write_generated(tmp_path, generate(conn, source(), samples=True))
        overrides = overrides_path(tmp_path, "shop")
        assert overrides.exists()  # a commented starter file, written once
        overrides.write_text("# hand edits\ntables:\n  - name: orders\n    description: Orders.\n")
        before = overrides.read_bytes()
        write_generated(tmp_path, generate(conn, source(), samples=False))
        assert overrides.read_bytes() == before
        layer = load_layer(tmp_path, source(), samples_allowed=True)
        assert layer.tables["orders"].description == "Orders."
        assert "sqlwarden init" in generated_path(tmp_path, "shop").read_text().splitlines()[0]

    def test_check_catalog(self, conn: psycopg.Connection, tmp_path: Path) -> None:
        write_generated(tmp_path, generate(conn, source(), samples=True))
        check_catalog(conn, load_layer(tmp_path, source(), samples_allowed=True))
        path = generated_path(tmp_path, "shop")
        path.write_text(path.read_text().replace("name: note", "name: remark"))
        with pytest.raises(SemanticError, match="remark"):
            check_catalog(conn, load_layer(tmp_path, source(), samples_allowed=True))
