"""The agent loop with scripted model replies and the test database (ADR 0005)."""

from collections.abc import Sequence
from typing import Any
from uuid import uuid4

import pytest

from sqlwarden.agent import answer, budget_chars
from sqlwarden.answer import Answer, SourceNotAllowed
from sqlwarden.audit import EventRecord, LlmCallRecord, RequestRecord
from sqlwarden.config import AgentSettings, Config, DataSourceConfig, Limits, ModelConfig
from sqlwarden.executor import DatabaseUnavailable
from sqlwarden.providers.base import ProviderError, ProviderRateLimited, ProviderUnavailable
from sqlwarden.providers.fake import FakeProvider
from sqlwarden.router import RetryOf, Router
from sqlwarden.semantic import Column, ForeignKeyEntry, Reference, SemanticLayer, Table
from tests.audit_fakes import RecordingAudit
from tests.conftest import TEST_SCHEMA

DSN_ENV = "SQLWARDEN_TEST_READER_DSN"
TABLES = ("customers", "orders")


def make_config(policy: str = "public", limits: Limits | None = None, **model: Any) -> Config:
    model = {"data_use": "local", **model}
    return Config(
        models=(ModelConfig(id="local", provider="ollama", model="m", **model),),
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
    config = config or make_config()
    result = answer(
        config,
        "shop",
        "How many orders were shipped?",
        Router(config, lambda _: provider),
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

    def test_model_unavailable_is_retried_once_then_raised(self) -> None:
        with pytest.raises(ProviderUnavailable):
            run(['["orders"]', ProviderUnavailable("down"), ProviderUnavailable("down")])

    def test_private_source_runs_on_a_local_model(self) -> None:
        result, _, _ = run(['["orders"]', sql("SELECT count(*) FROM orders")],
                           config=make_config(policy="private"))  # fmt: skip
        assert result.result is not None


def test_private_source_without_an_allowed_model_is_refused_before_anything_runs() -> None:
    audit = RecordingAudit()
    with pytest.raises(SourceNotAllowed, match="data policy"):
        run([], config=make_config(policy="private", data_use="may_train"), audit=audit)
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


# --- The model chain inside the loop (design 5.3, the rows the agent owns) ------------


def chain_config(**routing: Any) -> Config:
    base = make_config()
    models = (
        ModelConfig(id="first", provider="ollama", model="a", data_use="may_train"),
        ModelConfig(id="second", provider="ollama", model="b", data_use="no_training",
                    tier="paid"),
    )  # fmt: skip
    return base.model_copy(
        update={"models": models, "chain": ("first", "second"),
                "routing": base.routing.model_copy(update=routing)}
    )  # fmt: skip


def run_chain(
    replies: dict[str, list[str | ProviderError]],
    settings: AgentSettings | None = None,
    config: Config | None = None,
    retry: RetryOf | None = None,
) -> tuple[Answer, dict[str, FakeProvider], RecordingAudit]:
    fakes = {m: FakeProvider(r, model_id=m) for m, r in replies.items()}
    audit = RecordingAudit()
    config = config or chain_config()
    result = answer(
        config, "shop", "How many orders were shipped?",
        Router(config, lambda m: fakes[m.id]), audit, make_layer(),
        settings=settings or AgentSettings(linking=False), retry=retry,
    )  # fmt: skip
    return result, fakes, audit


BAD = sql("SELECT nope FROM orders")


def bads(prefix: str, n: int) -> list[str | ProviderError]:
    """Different failing SQL each time, so no repair counts as repeated."""
    return [sql(f"SELECT {prefix}{i} FROM orders") for i in range(n)]


@pytest.mark.db
class TestChain:
    def test_a_user_retry_starts_after_the_model_that_answered(self) -> None:
        earlier = uuid4()
        result, _, audit = run_chain(
            {"first": [], "second": [sql("SELECT count(*) FROM orders")]},
            retry=RetryOf(earlier, "first"),
        )
        assert result.result is not None
        assert result.model_id == "second"
        assert result.retry_of == earlier
        assert audit.of(RequestRecord)[0].retry_of == earlier
        assert [(n.model_id, n.action) for n in result.route] == [("second", "started")]

    def test_a_retry_on_the_last_model_still_repairs_there(self) -> None:
        result, _, _ = run_chain(
            {"first": [], "second": [BAD, sql("SELECT count(*) FROM orders")]},
            retry=RetryOf(uuid4(), "second"),
        )
        assert result.result is not None
        assert len(result.attempts) == 2

    def test_a_first_request_is_not_a_retry(self) -> None:
        result, _, audit = run_chain({"first": [sql("SELECT 1")]})
        assert result.retry_of is None
        assert audit.of(RequestRecord)[0].retry_of is None

    def test_repairs_run_out_then_the_next_model_gets_the_last_sql(self) -> None:
        bad: list[str | ProviderError] = [
            BAD, sql("SELECT nope2 FROM orders"), sql("SELECT nope3 FROM orders")
        ]  # fmt: skip
        result, fakes, _ = run_chain({"first": bad, "second": [sql("SELECT count(*) FROM orders")]})
        assert result.result is not None
        assert [c.model_id for c in result.calls] == ["first"] * 3 + ["second"]
        escalated = fakes["second"].prompts[0]
        assert "SELECT nope3 FROM orders" in escalated  # the last SQL and what was wrong
        assert "does not exist" in escalated
        assert [(n.model_id, n.action, n.reason) for n in result.route] == [
            ("first", "escalated", "attempt_limit")
        ]
        assert result.model_id == "second"

    def test_a_repeated_sql_escalates_at_once(self) -> None:
        result, fakes, _ = run_chain(
            {"first": [BAD, BAD], "second": [sql("SELECT count(*) FROM orders")]}
        )
        assert result.result is not None
        assert len(fakes["first"].prompts) == 2
        assert result.route[0].reason == "repeated"

    def test_an_unusable_answer_is_repaired_on_the_same_model(self) -> None:
        result, fakes, _ = run_chain(
            {"first": ["I cannot help with that.", sql("SELECT count(*) FROM orders")],
             "second": []}
        )  # fmt: skip
        assert result.result is not None
        assert result.attempts[0].rejection is not None  # no SQL: a parse error, repaired
        assert fakes["second"].prompts == []

    def test_a_write_stops_and_never_escalates(self) -> None:
        result, fakes, _ = run_chain({"first": [sql("DELETE FROM orders")], "second": []})
        assert result.stop_reason == "unsafe"
        assert fakes["second"].prompts == [] and result.route == ()

    def test_the_last_model_running_out_stops_the_request(self) -> None:
        result, _, _ = run_chain(
            {"first": bads("a", 3), "second": bads("b", 3)},
            config=chain_config(max_model_calls=20),
        )
        assert result.stop_reason == "attempt_limit"
        assert len(result.attempts) == 6

    def test_a_rate_limit_moves_on_without_using_an_attempt(self) -> None:
        result, _, audit = run_chain(
            {"first": [ProviderRateLimited("429")], "second": [sql("SELECT count(*) FROM orders")]}
        )
        assert result.result is not None and len(result.attempts) == 1
        assert result.route[0].reason == "rate_limited"
        assert audit.of(LlmCallRecord)[-1].fallback_reason == "first: rate_limited"

    def test_paid_call_limit_stops_the_request(self) -> None:
        result, fakes, _ = run_chain(
            {"first": bads("a", 3), "second": bads("b", 2)},
            config=chain_config(max_paid_calls=1),
        )
        assert result.stop_reason == "request_limit"
        assert "1 paid" in (result.stop_detail or "")
        assert len(fakes["second"].prompts) == 1

    def test_model_call_limit_stops_the_request(self) -> None:
        result, _, _ = run_chain({"first": [BAD, sql("SELECT x FROM orders")]},
                                 config=chain_config(max_model_calls=2))  # fmt: skip
        assert result.stop_reason == "request_limit"
        assert len(result.attempts) == 2

    def test_database_unavailable_stops_and_no_other_model_is_tried(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(DSN_ENV, "postgresql://nobody@127.0.0.1:1/none")
        with pytest.raises(DatabaseUnavailable):
            run_chain({"first": [sql("SELECT 1")], "second": [sql("SELECT 1")]})


def test_evaluation_profile_is_one_model() -> None:
    config = chain_config()
    from sqlwarden.evaluation.runner import agent_answers

    with pytest.raises(ValueError, match="one model"):
        agent_answers(config, FakeProvider([], "first"), RecordingAudit(), {}, AgentSettings())
