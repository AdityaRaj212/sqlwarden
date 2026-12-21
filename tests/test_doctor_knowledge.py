"""What `sqlwarden doctor` says about a source's knowledge search (ADR 0040). No database."""

import pytest

from sqlwarden.config import AgentSettings, Config, DataSourceConfig, EmbeddingConfig, ModelConfig
from sqlwarden.doctor import Finding, knowledge_finding
from sqlwarden.knowledge import Entry

ENTRIES = (Entry("Active customer", "One order in 90 days."), Entry("Churn", "No orders."))
EMBEDDING = EmbeddingConfig(
    base_url="https://host/v1", model="emb-2", data_use="may_train", api_key_env="TEST_EMB_KEY"
)


def config(
    policy: str = "public",
    embedding: EmbeddingConfig | None = EMBEDDING,
    agent: AgentSettings | None = None,
) -> Config:
    return Config(
        models=(ModelConfig(id="m", provider="ollama", model="m", data_use="local"),),
        chain=("m",),
        data_sources=(
            DataSourceConfig.model_validate(
                {"name": "shop", "dsn_env": "X", "tables": ["t"], "data_policy": policy}
            ),
        ),
        embedding=embedding,
        agent=agent or AgentSettings(),
    )


def finding(c: Config, entries: tuple[Entry, ...] = ENTRIES) -> Finding | None:
    return knowledge_finding(c, c.data_source("shop"), entries)


@pytest.fixture(autouse=True)
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_EMB_KEY", "secret")


def test_no_file_or_switched_off_says_nothing() -> None:
    assert finding(config(), ()) is None
    assert finding(config(agent=AgentSettings(knowledge=False))) is None


def test_hybrid_names_the_model() -> None:
    assert finding(config()) == Finding("ok", "knowledge", "2 entries; hybrid search with emb-2")


@pytest.mark.parametrize(
    ("c", "why"),
    [
        (config(embedding=None), "no embedding model configured"),
        (config(policy="private"), "the data policy does not allow the embedding model"),
        (config(agent=AgentSettings(knowledge_search="keyword")), None),
    ],
)
def test_keyword_search_says_why(c: Config, why: str | None) -> None:
    message = "2 entries; keyword search" + (f" ({why})" if why else "")
    assert finding(c) == Finding("ok", "knowledge", message)


def test_a_missing_key_is_a_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_EMB_KEY")
    assert finding(config()) == Finding(
        "warn", "knowledge", "2 entries; keyword search, as TEST_EMB_KEY is not set"
    )
