"""The agent loop with scripted model replies and the test database (ADR 0005)."""

from collections.abc import Sequence
from typing import Any

import pytest

from sqlwarden.agent import answer, budget_chars
from sqlwarden.answer import Answer, SourceNotAllowed
from sqlwarden.audit import EventRecord, LlmCallRecord, RequestRecord
from sqlwarden.config import AgentSettings, Config, DataSourceConfig, Limits, ModelConfig
from sqlwarden.providers.base import ProviderError, ProviderUnavailable
from sqlwarden.providers.fake import FakeProvider
from sqlwarden.semantic import Column, ForeignKeyEntry, Reference, SemanticLayer, Table
from tests.audit_fakes import RecordingAudit
from tests.conftest import TEST_SCHEMA

DSN_ENV = "SQLWARDEN_TEST_READER_DSN"
TABLES = ("customers", "orders")


def make_config(policy: str = "public", limits: Limits | None = None, **model: Any) -> Config:
    return Config(
        models=(ModelConfig(id="local", provider="ollama", model="m", data_use="local", **model),),
        chain=("local",),
        data_sources=(
            DataSourceConfig.model_validate(
                {
                    "name": "shop",
                    "dsn_env": DSN_ENV,
                    "schema": TEST_SCHEMA,
                    "tables": TABLES,
                    "data_policy": policy,
                    "limits": (limits or Limits()).model_dump(),
                }
            ),
        ),
    )


def make_layer() -> SemanticLayer:
    def col(name: str, type_: str = "integer", samples: tuple[str, ...] = ()) -> Column:
        return Column(name, type_, False, None, None, samples)

    return SemanticLayer(
        source="shop",
        db_schema=TEST_SCHEMA,
        tables={
            "customers": Table(
                "customers", None, (col("id"), col("name", "text", ("Ada",))), ("id",), ()
            ),
            "orders": Table(
                "orders",
                "One row per order.",
                (col("id"), col("customer_id"), col("status", "text", ("shipped",))),
                ("id",),
                (
                    ForeignKeyEntry(
                        columns=("customer_id",),
                        references=Reference(table="customers", columns=("id",)),
                    ),
                ),
            ),
        },
        glossary=(),
        overrides_used=False,
        values={"orders": {"status": ("cancelled", "shipped")}},
    )


def sql(text: str) -> str:
    return f"```sql\n{text}\n```"


def run(
    replies: Sequence[str | ProviderError],
    settings: AgentSettings | None = None,
    config: Config | None = None,
    audit: RecordingAudit | None = None,
) -> tuple[Answer, FakeProvider, RecordingAudit]:
    provider = FakeProvider(replies, model_id="local")
    audit = audit or RecordingAudit()
    result = answer(
        config or make_config(),
        "shop",
        "How many orders were shipped?",
        provider,
        audit,
        make_layer(),
        evidence="shipped is a status",
        settings=settings,
    )
    return result, provider, audit


ALL_ON = AgentSettings(values=True, rules=True, examples=True)


def schema_of(prompt: str) -> str:
    """The schema section only: the examples have their own CREATE TABLE lines."""
    return prompt.split("### Schema (")[1].split("\n### ")[0]


def purposes(audit: RecordingAudit) -> list[str]:
    return [r.purpose for r in audit.records if isinstance(r, LlmCallRecord)]


@pytest.fixture(autouse=True)
def reader_env(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if "db" in request.keywords:
        monkeypatch.setenv(DSN_ENV, request.getfixturevalue("reader_dsn"))


@pytest.mark.db
class TestLoop:
    def test_link_then_answer(self) -> None:
        result, provider, audit = run(
            ['["orders"]', sql("SELECT count(*) FROM orders WHERE status = 'shipped'")]
        )
        assert result.result is not None and result.result.rows == [(2,)]
        assert result.stop_reason is None
        assert result.linking is not None and result.linking.tables == ("orders",)
        link_prompt, sql_prompt = provider.prompts
        assert "customers: Columns: id, name" in link_prompt
        schema = schema_of(sql_prompt)
        assert "CREATE TABLE orders" in schema and "CREATE TABLE customers" not in schema
        assert purposes(audit) == ["link", "generate"]
        link_event = next(e for e in audit.records if isinstance(e, EventRecord))
        assert (link_event.stage, link_event.decision, link_event.attempt) == ("link", "linked", 0)

    def test_repairs_with_feedback_and_widens_after_a_missing_column(self) -> None:
        result, provider, audit = run(
            [
                '["orders"]',
                sql("SELECT nme FROM orders"),
                sql("SELECT c.name FROM customers c JOIN orders o ON o.customer_id = c.id"),
            ]
        )
        assert result.result is not None
        assert len(result.attempts) == 2
        assert result.widened_at == 2
        repair_prompt = provider.prompts[2]
        assert "Previous attempt (untrusted" in repair_prompt
        assert "SELECT nme FROM orders" in repair_prompt
        assert 'column "nme" does not exist' in repair_prompt
        assert "CREATE TABLE customers" in schema_of(repair_prompt)  # the whole schema now
        assert purposes(audit) == ["link", "generate", "repair"]
        attempts = [e.attempt for e in audit.records if isinstance(e, EventRecord)]
        assert attempts == [0, 1, 1, 2, 2]  # link; allowlist and execute, twice

    def test_stops_when_a_repair_repeats_the_sql(self) -> None:
        bad = sql("SELECT nope FROM orders")
        result, provider, _ = run(["[]", bad, "```sql\nSELECT  nope\nFROM orders\n```", bad])
        assert result.stop_reason == "repeated"
        assert len(result.attempts) == 2
        assert len(provider.prompts) == 3  # the third prompt would equal the second

    def test_feedback_says_where_a_column_is(self) -> None:
        replies = ['["orders"]', sql("SELECT o.name FROM orders o"), sql("SELECT 1")]
        _, provider, _ = run(replies)
        assert "A column name is in table customers." in provider.prompts[2]
        replies = ['["orders"]', sql("SELECT nickname FROM orders"), sql("SELECT 1")]
        _, provider, _ = run(replies)
        assert "No table in the schema has a column nickname." in provider.prompts[2]

    def test_feedback_on_backticks(self) -> None:
        replies = ['["orders"]', sql("SELECT `status` FROM orders"), sql("SELECT 1")]
        _, provider, _ = run(replies)
        assert "double quotes, not backticks" in provider.prompts[2]

    def test_stops_at_the_attempt_limit(self) -> None:
        result, provider, _ = run(
            ["[]", sql("SELECT nope FROM orders"), sql("SELECT nah FROM orders"),
             sql("SELECT nix FROM orders")]
        )  # fmt: skip
        assert result.stop_reason == "attempt_limit"
        assert len(result.attempts) == 3
        assert len(provider.prompts) == 4  # link and three attempts, nothing more
        assert result.linking is not None and result.linking.fallback == "empty"

    @pytest.mark.parametrize(
        ("reply", "reason"),
        [
            ("DELETE FROM orders", "not_a_query"),
            ("WITH x AS (DELETE FROM orders RETURNING *) SELECT * FROM x", "write"),
            ("SELECT 1; DROP TABLE orders", "multiple_statements"),
        ],
    )
    def test_stops_at_once_on_a_write(self, reply: str, reason: str) -> None:
        result, provider, _ = run(['["orders"]', sql(reply), sql("SELECT 1")])
        assert result.stop_reason == "unsafe"
        assert result.rejection is not None and result.rejection.reason == reason
        assert len(result.attempts) == 1
        assert len(provider.prompts) == 2  # no repair was asked for

    def test_a_result_too_large_is_not_repaired(self) -> None:
        config = make_config(limits=Limits(max_result_bytes=5))  # "Ada" and "Grace" are 8
        result, _, _ = run(['["customers"]', sql("SELECT name FROM customers")], config=config)
        assert result.failure is not None and result.failure.kind == "result_too_large"
        assert result.stop_reason == "not_repairable"

    def test_zero_rows_is_an_answer(self) -> None:
        result, provider, _ = run(['["orders"]', sql("SELECT id FROM orders WHERE id < 0")])
        assert result.result is not None and result.result.rows == []
        assert len(provider.prompts) == 2

    def test_rejections_are_repaired(self) -> None:
        result, _, _ = run(
            ['["orders"]', sql("SELECT pg_sleep(1)"), sql("SELECT count(*) FROM orders")]
        )
        assert [a.rejection.reason if a.rejection else "rows" for a in result.attempts] == [
            "function_not_allowed",
            "rows",
        ]

    def test_without_linking_or_repair(self) -> None:
        settings = AgentSettings(linking=False, max_attempts=1)
        result, provider, _ = run([sql("SELECT nope FROM orders")], settings=settings)
        assert result.linking is None
        assert result.stop_reason == "attempt_limit"
        assert len(provider.prompts) == 1
        assert "CREATE TABLE customers" in schema_of(provider.prompts[0])

    def test_without_the_semantic_layer(self) -> None:
        settings = AgentSettings(semantic=False, linking=False)
        _, provider, _ = run([sql("SELECT 1")], settings=settings)
        assert "One row per order" not in provider.prompts[0]
        assert "Example values" not in provider.prompts[0]

    def test_rules_examples_and_matched_values(self) -> None:
        result, provider, _ = run(['["orders"]', sql("SELECT 1")], settings=ALL_ON)
        prompt = provider.prompts[1]
        assert "### PostgreSQL rules (trusted" in prompt
        assert "### Examples on a different database (trusted" in prompt
        assert "### Stored values that match words of the question (untrusted" in prompt
        assert "\norders.status: 'shipped'\n" in prompt
        assert result.matched_values == ("orders.status: shipped",)
        assert "PostgreSQL rules" not in provider.prompts[0]  # linking is unchanged

    @pytest.mark.parametrize(
        ("setting", "heading"),
        [
            ("rules", "PostgreSQL rules"),
            ("examples", "Examples on a different database"),
            ("values", "Stored values that match"),
        ],
    )
    def test_each_can_be_switched_off(self, setting: str, heading: str) -> None:
        settings = ALL_ON.model_copy(update={setting: False})
        result, provider, _ = run(['["orders"]', sql("SELECT 1")], settings=settings)
        assert heading not in provider.prompts[1]
        assert (result.matched_values == ()) == (setting == "values")

    def test_defaults_leave_them_out(self) -> None:
        # ADR 0018's rule after the M4b runs: available behind a setting, off by default.
        result, provider, _ = run(['["orders"]', sql("SELECT 1")])
        for heading in ("PostgreSQL rules", "Examples on a different", "Stored values that"):
            assert heading not in provider.prompts[1]
        assert result.matched_values == ()

    def test_a_schema_too_large_for_the_model(self) -> None:
        config = make_config(context_tokens=200, max_output_tokens=100)
        result, provider, _ = run([], settings=AgentSettings(linking=False), config=config)
        assert result.stop_reason == "context_too_large"
        assert result.attempts == () and provider.prompts == []

    def test_model_unavailable_is_raised_and_recorded(self) -> None:
        with pytest.raises(ProviderUnavailable):
            run(['["orders"]', ProviderUnavailable("down")])


def test_private_source_is_refused_before_anything_runs() -> None:
    audit = RecordingAudit()
    with pytest.raises(SourceNotAllowed):
        run([], config=make_config(policy="private"), audit=audit)
    assert audit.records == []


def test_request_is_recorded_first() -> None:
    audit = RecordingAudit(fail_on_write=1)
    with pytest.raises(Exception, match="audit"):
        run(['["orders"]'], audit=audit)
    assert not any(isinstance(r, RequestRecord) for r in audit.records)


def test_budget_leaves_room_for_the_reply() -> None:
    model = ModelConfig(
        id="x", provider="ollama", model="m", data_use="local",
        context_tokens=8192, max_output_tokens=2048,
    )  # fmt: skip
    assert budget_chars(model) == (8192 - 2048) * 2.5
