"""The single-attempt flow end to end, with a fake model and the test database."""

import pytest

from sqlwarden.ask import SourceNotAllowed, ask
from sqlwarden.config import Config, DataSourceConfig, ModelConfig
from sqlwarden.providers.fake import FakeProvider
from sqlwarden.schema_info import SchemaError
from tests.conftest import TEST_SCHEMA

DSN_ENV = "SQLWARDEN_TEST_READER_DSN"


def make_config(tables: tuple[str, ...] = ("items",), policy: str = "public") -> Config:
    return Config(
        models=(ModelConfig(id="local", provider="ollama", model="m", data_use="local"),),
        chain=("local",),
        data_sources=(
            DataSourceConfig.model_validate(
                {
                    "name": "test",
                    "dsn_env": DSN_ENV,
                    "schema": TEST_SCHEMA,
                    "tables": tables,
                    "data_policy": policy,
                }
            ),
        ),
    )


@pytest.fixture
def reader_env(reader_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(DSN_ENV, reader_dsn)


@pytest.mark.db
@pytest.mark.usefixtures("reader_env")
class TestWithDatabase:
    def test_question_returns_rows_and_sql(self) -> None:
        model = FakeProvider(["```sql\nSELECT name FROM items ORDER BY id\n```"])
        result = ask(make_config(), "test", "List the item names.", model, evidence="by id")
        assert result.result is not None
        assert result.result.rows == [("apple",), ("pear",), ("plum",)]
        assert result.sql_executed == f"SELECT name FROM {TEST_SCHEMA}.items ORDER BY id"
        assert result.model_id == "fake"

    def test_prompt_has_only_the_sources_tables(self) -> None:
        model = FakeProvider(["SELECT 1"])
        ask(make_config(), "test", "List the item names.", model, evidence="by id")
        prompt = model.prompts[0]
        assert "CREATE TABLE items (\n  id integer,\n  name text\n);" in prompt
        assert "secrets" not in prompt
        assert "Question: List the item names." in prompt
        assert "Hint: by id" in prompt

    @pytest.mark.parametrize(
        ("sql", "reason"),
        [
            ("DELETE FROM items", "not_a_query"),
            ("WITH x AS (DELETE FROM items RETURNING *) SELECT * FROM x", "write"),
            ("SELECT 1; DROP TABLE items", "multiple_statements"),
            ("SELECT * FROM secrets", "unknown_table"),
            ("SELECT pg_sleep(10)", "function_not_allowed"),
        ],
    )
    def test_hostile_sql_is_rejected_before_execution(self, sql: str, reason: str) -> None:
        result = ask(make_config(), "test", "q", FakeProvider([sql]))
        assert result.rejection is not None
        assert result.rejection.reason == reason
        assert result.sql_executed is None
        assert result.result is None

    def test_database_error_is_reported(self) -> None:
        result = ask(make_config(), "test", "q", FakeProvider(["SELECT colour FROM items"]))
        assert result.failure is not None
        assert result.failure.kind == "database_error"
        assert "colour" in result.failure.message

    def test_table_not_readable_by_the_role(self) -> None:
        with pytest.raises(SchemaError, match="secrets"):
            ask(make_config(tables=("items", "secrets")), "test", "q", FakeProvider([]))


def test_private_source_is_refused_before_anything_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    # No DSN and no scripted reply: connecting or calling the model would fail the test.
    monkeypatch.delenv(DSN_ENV, raising=False)
    model = FakeProvider([])
    with pytest.raises(SourceNotAllowed, match="only public data sources"):
        ask(make_config(policy="private"), "test", "q", model)
    assert model.prompts == []
