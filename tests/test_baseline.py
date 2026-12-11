"""The baseline (ADR 0013): one prompt, one attempt, with a fake model and the test database."""

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from sqlwarden.answer import Answer, SourceNotAllowed
from sqlwarden.audit import AuditLog, AuditUnavailable, PostgresAuditLog
from sqlwarden.baseline import answer_baseline
from sqlwarden.config import Config, DataSourceConfig, ModelConfig
from sqlwarden.providers.base import ProviderError
from sqlwarden.providers.fake import FakeProvider
from sqlwarden.schema_info import SchemaError
from tests.audit_fakes import RecordingAudit
from tests.conftest import TEST_SCHEMA

DSN_ENV = "SQLWARDEN_TEST_READER_DSN"


def local_model(replies: list[str | ProviderError]) -> FakeProvider:
    return FakeProvider(replies, model_id="local")


def make_config(
    tables: tuple[str, ...] = ("items",), policy: str = "public", data_use: str = "local"
) -> Config:
    return Config(
        models=(
            ModelConfig.model_validate(
                {"id": "local", "provider": "ollama", "model": "m", "data_use": data_use}
            ),
        ),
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


def ask(
    config: Config,
    source: str,
    question: str,
    provider: FakeProvider,
    evidence: str | None = None,
    audit: AuditLog | None = None,
) -> Answer:
    """The baseline with an in-memory audit log unless a test passes its own."""
    return answer_baseline(config, source, question, provider, audit or RecordingAudit(), evidence)


@pytest.fixture
def reader_env(reader_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(DSN_ENV, reader_dsn)


@pytest.mark.db
@pytest.mark.usefixtures("reader_env")
class TestWithDatabase:
    def test_question_returns_rows_and_sql(self) -> None:
        model = local_model(["```sql\nSELECT name FROM items ORDER BY id\n```"])
        result = ask(make_config(), "test", "List the item names.", model, evidence="by id")
        assert result.result is not None
        assert result.result.rows == [("apple",), ("pear",), ("plum",)]
        assert result.sql_executed == f"SELECT name FROM {TEST_SCHEMA}.items ORDER BY id"
        assert result.model_id == "local"
        # Kept for evaluation records: the raw reply, before the SQL is extracted.
        assert result.model_reply == "```sql\nSELECT name FROM items ORDER BY id\n```"
        assert result.model_ms >= 0

    def test_prompt_has_only_the_sources_tables(self) -> None:
        model = local_model(["SELECT 1"])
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
        result = ask(make_config(), "test", "q", local_model([sql]))
        assert result.rejection is not None
        assert result.rejection.reason == reason
        assert result.sql_executed is None
        assert result.result is None

    def test_database_error_is_reported(self) -> None:
        result = ask(make_config(), "test", "q", local_model(["SELECT colour FROM items"]))
        assert result.failure is not None
        assert result.failure.kind == "database_error"
        assert "colour" in result.failure.message

    def test_table_not_readable_by_the_role(self) -> None:
        with pytest.raises(SchemaError, match="secrets"):
            ask(make_config(tables=("items", "secrets")), "test", "q", local_model([]))


def test_private_source_is_refused_before_anything_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    # No DSN and no scripted reply: connecting or calling the model would fail the test.
    monkeypatch.delenv(DSN_ENV, raising=False)
    model = local_model([])
    with pytest.raises(SourceNotAllowed, match="data policy"):
        ask(make_config(policy="private", data_use="may_train"), "test", "q", model)
    assert model.prompts == []


def test_a_model_outside_the_allowed_chain_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(DSN_ENV, raising=False)
    model = FakeProvider([], model_id="not-configured")
    with pytest.raises(SourceNotAllowed, match="does not allow"):
        ask(make_config(), "test", "q", model)
    assert model.prompts == []


@pytest.mark.db
@pytest.mark.usefixtures("reader_env")
class TestAudit:
    def test_request_model_call_and_attempt_are_recorded(
        self, audit_dsn: str, audit_admin: psycopg.Connection
    ) -> None:
        model = local_model(["SELECT name FROM items"])
        with PostgresAuditLog(audit_dsn) as audit:
            result = ask(make_config(), "test", "Names?", model, audit=audit)
        request = audit_admin.execute(
            "SELECT entry_point, data_source, question, length(config_hash)"
            " FROM audit_request WHERE request_id = %s",
            (result.request_id,),
        ).fetchone()
        assert request == ("cli", "test", "Names?", 64)
        call = audit_admin.execute(
            "SELECT purpose, model_id, tier, outcome FROM llm_call WHERE request_id = %s",
            (result.request_id,),
        ).fetchone()
        assert call == ("generate", "local", "free", "ok")
        events = audit_admin.execute(
            "SELECT stage, decision, row_count FROM audit_event"
            " WHERE request_id = %s ORDER BY event_id",
            (result.request_id,),
        ).fetchall()
        assert events == [("allowlist", "accepted", None), ("execute", "succeeded", 3)]

    def test_audit_database_down_means_nothing_runs(self, audit_dsn: str) -> None:
        model = local_model(["SELECT name FROM items"])
        with pytest.raises(AuditUnavailable):
            ask(make_config(), "test", "q", model, audit=PostgresAuditLog(
                make_conninfo(audit_dsn, port=1)
            ))  # fmt: skip
        assert model.prompts == []

    def test_request_not_recorded_means_no_model_call(self) -> None:
        model = local_model(["SELECT name FROM items"])
        with pytest.raises(AuditUnavailable):
            ask(make_config(), "test", "q", model, audit=RecordingAudit(fail_on_write=1))
        assert model.prompts == []
