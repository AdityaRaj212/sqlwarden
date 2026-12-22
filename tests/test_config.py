from pathlib import Path

import pytest

from sqlwarden.config import Config, ConfigError, load_config

VALID = """
models:
  - id: local
    provider: ollama
    model: qwen2.5-coder:7b
    data_use: local
chain: [local]
data_sources:
  - name: superhero
    dsn_env: TEST_SUPERHERO_DSN
    tables: [superhero, publisher]
    data_policy: public
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "sqlwarden.yaml"
    path.write_text(text)
    return path


def test_loads_a_valid_file_with_defaults(tmp_path: Path) -> None:
    config = load_config(write(tmp_path, VALID))
    source = config.data_source("superhero")
    assert source.tables == ("superhero", "publisher")
    assert source.db_schema == "public"
    assert source.limits.row_limit == 1_000
    model = config.model("local")
    assert model.context_tokens == 8192
    assert model.temperature == 0.0


def test_data_policy_defaults_to_private(tmp_path: Path) -> None:
    config = load_config(write(tmp_path, VALID.replace("    data_policy: public\n", "")))
    assert config.data_source("superhero").data_policy == "private"


def test_a_source_is_closed_to_mcp_unless_opened(tmp_path: Path) -> None:
    # F20, ADR 0031: whatever the data policy, MCP is off until the configuration says so.
    assert load_config(write(tmp_path, VALID)).data_source("superhero").mcp is False
    opened = load_config(write(tmp_path, VALID + "    mcp: true\n"))
    assert opened.data_source("superhero").mcp is True


def test_unknown_key_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="row_limt"):
        load_config(write(tmp_path, VALID + "    row_limt: 5\n"))


def test_chain_must_name_known_models(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="unknown models"):
        load_config(write(tmp_path, VALID.replace("chain: [local]", "chain: [local, other]")))


def test_unsupported_provider_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="provider"):
        load_config(write(tmp_path, VALID.replace("provider: ollama", "provider: gemini")))


def test_a_source_needs_tables(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="tables"):
        load_config(write(tmp_path, VALID.replace("tables: [superhero, publisher]", "tables: []")))


def test_unknown_data_source(tmp_path: Path) -> None:
    config = load_config(write(tmp_path, VALID))
    with pytest.raises(ConfigError, match="unknown data source"):
        config.data_source("nope")


def test_dsn_comes_from_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = load_config(write(tmp_path, VALID)).data_source("superhero")
    monkeypatch.delenv("TEST_SUPERHERO_DSN", raising=False)
    with pytest.raises(ConfigError, match="TEST_SUPERHERO_DSN"):
        source.dsn()
    monkeypatch.setenv("TEST_SUPERHERO_DSN", "postgresql://x")
    assert source.dsn() == "postgresql://x"


def test_invalid_yaml(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_config(write(tmp_path, "models: [unclosed"))


def test_yaml_tags_are_not_executed(tmp_path: Path) -> None:
    # safe_load refuses Python object tags instead of constructing them.
    with pytest.raises(ConfigError):
        load_config(write(tmp_path, "!!python/object/apply:os.system ['true']"))


class TestSemanticAndAgentSettings:
    """M4: semantic files, sample values and the agent's switches."""

    def test_defaults(self, tmp_path: Path) -> None:
        config = load_config(write(tmp_path, VALID))
        # Relative to the configuration file, not to the working directory.
        assert config.semantic_dir == tmp_path / "semantic"
        assert config.sample_values == "all"
        assert (config.agent.semantic, config.agent.linking) == (True, True)
        assert config.agent.max_attempts == 3
        # Off by ADR 0018's rule: no measurable difference on the M4b tuning runs.
        assert (config.agent.values, config.agent.rules, config.agent.examples) == (False,) * 3
        source = config.data_source("superhero")
        assert source.exclude_columns == ()
        assert config.samples_allowed(source)

    def test_public_only_samples(self, tmp_path: Path) -> None:
        text = VALID + "sample_values: public_only\n"
        config = load_config(write(tmp_path, text))
        assert config.samples_allowed(config.data_source("superhero"))
        private = load_config(write(tmp_path, text.replace("data_policy: public", "")))
        assert not private.samples_allowed(private.data_source("superhero"))

    def test_a_source_can_turn_samples_off(self, tmp_path: Path) -> None:
        config = load_config(write(tmp_path, VALID + "    sample_values: false\n"))
        assert not config.samples_allowed(config.data_source("superhero"))

    def test_excluded_columns_name_configured_tables(self, tmp_path: Path) -> None:
        good = VALID + "    exclude_columns: [superhero.full_name]\n"
        assert load_config(write(tmp_path, good)).data_source("superhero").exclude_columns == (
            "superhero.full_name",
        )
        for bad in ("full_name", "colour.name"):
            with pytest.raises(ConfigError, match="exclude_columns"):
                load_config(write(tmp_path, VALID + f"    exclude_columns: [{bad}]\n"))

    def test_attempt_limit_is_bounded(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="max_attempts"):
            load_config(write(tmp_path, VALID + "agent:\n  max_attempts: 0\n"))

    def test_hash_does_not_depend_on_where_the_file_is(self, tmp_path: Path) -> None:
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        first = load_config(write(tmp_path / "a", VALID))
        second = load_config(write(tmp_path / "b", VALID))
        assert first.config_hash() == second.config_hash()
        changed = load_config(write(tmp_path / "a", VALID + "agent:\n  linking: false\n"))
        assert changed.config_hash() != first.config_hash()


HOSTED = """
  - id: groq-free
    provider: openai_compatible
    base_url: https://api.groq.com/openai/v1
    model: openai/gpt-oss-120b
    api_key_env: TEST_GROQ_KEY
    data_use: may_train
    reasoning_effort: low
  - id: gemini-paid
    provider: openai_compatible
    base_url: https://generativelanguage.googleapis.com/v1beta/openai
    model: gemini-3.5-flash-lite
    api_key_env: TEST_GEMINI_KEY
    data_use: no_training
    tier: paid
    temperature: null
    seed: null
"""


class TestModelsAndRouting:
    """M5: hosted models through one OpenAI-compatible adapter (ADR 0024), and routing."""

    def config_text(self) -> str:
        return VALID.replace("chain: [local]", HOSTED + "chain: [groq-free, local, gemini-paid]")

    def test_hosted_models_load(self, tmp_path: Path) -> None:
        config = load_config(write(tmp_path, self.config_text()))
        groq = config.model("groq-free")
        assert groq.provider == "openai_compatible"
        assert groq.reasoning_effort == "low"
        assert (groq.temperature, groq.seed) == (0.0, 0)
        gemini = config.model("gemini-paid")
        # Some models reject temperature or seed (ADR 0024): null means "not sent".
        assert (gemini.temperature, gemini.seed) == (None, None)
        assert config.chain == ("groq-free", "local", "gemini-paid")

    def test_api_key_comes_from_the_environment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        groq = load_config(write(tmp_path, self.config_text())).model("groq-free")
        monkeypatch.delenv("TEST_GROQ_KEY", raising=False)
        assert groq.api_key() is None
        monkeypatch.setenv("TEST_GROQ_KEY", "secret")
        assert groq.api_key() == "secret"
        assert "secret" not in load_config(write(tmp_path, self.config_text())).config_hash()

    def test_unknown_reasoning_effort(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="reasoning_effort"):
            load_config(write(tmp_path, self.config_text().replace("effort: low", "effort: max")))

    def test_routing_defaults(self, tmp_path: Path) -> None:
        routing = load_config(write(tmp_path, VALID)).routing
        # Raised from 8 and 3 for the reviewer's three calls (design-v2 section 6)
        assert routing.max_model_calls == 10
        assert routing.max_paid_calls == 10
        assert routing.deadline_seconds == 300
        assert routing.cool_down_seconds == 60

    def test_routing_limits_are_bounded(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="max_model_calls"):
            load_config(write(tmp_path, VALID + "routing:\n  max_model_calls: 0\n"))
        text = VALID + "routing:\n  deadline_seconds: null\n  max_paid_calls: 0\n"
        routing = load_config(write(tmp_path, text)).routing
        assert (routing.deadline_seconds, routing.max_paid_calls) == (None, 0)


class TestKnowledgeAndEmbedding:
    """ADR 0040: knowledge on, hybrid search, an embedding model under the data policy."""

    EMBEDDING = """
embedding:
  base_url: https://openrouter.ai/api/v1
  model: google/gemini-embedding-2
  api_key_env: TEST_EMBEDDING_KEY
  data_use: may_train
"""

    def config(self, tmp_path: Path, extra: str = "", policy: str = "public") -> Config:
        text = VALID.replace("data_policy: public", f"data_policy: {policy}") + extra
        return load_config(write(tmp_path, text))

    def test_knowledge_is_on_and_hybrid_by_default(self, tmp_path: Path) -> None:
        agent = self.config(tmp_path).agent
        assert (agent.knowledge, agent.knowledge_search, agent.knowledge_entries) == (
            True, "hybrid", 5,
        )  # fmt: skip

    def test_no_embedding_section_means_no_embedding_model(self, tmp_path: Path) -> None:
        config = self.config(tmp_path)
        assert config.embedding is None
        assert config.embedding_for(config.data_source("superhero")) is None

    def test_the_embedding_model_loads_with_a_short_timeout(self, tmp_path: Path) -> None:
        embedding = self.config(tmp_path, self.EMBEDDING).embedding
        assert embedding is not None
        assert (embedding.model, embedding.data_use) == ("google/gemini-embedding-2", "may_train")
        assert embedding.timeout_seconds == 10.0

    @pytest.mark.parametrize(
        ("policy", "allow", "data_use", "allowed"),
        [
            ("public", False, "may_train", True),
            ("private", False, "may_train", False),  # S21
            ("private", True, "may_train", True),
            ("private", False, "no_training", True),
            ("private", False, "local", True),
        ],
    )
    def test_the_data_policy_decides_whether_a_source_may_use_it(
        self, tmp_path: Path, policy: str, allow: bool, data_use: str, allowed: bool
    ) -> None:
        extra = self.EMBEDDING.replace("may_train", data_use)
        text = VALID.replace("data_policy: public", f"data_policy: {policy}")
        if allow:
            text = text.replace("data_policy:", "allow_may_train: true\n    data_policy:")
        config = load_config(write(tmp_path, text + extra))
        assert (config.embedding_for(config.data_source("superhero")) is not None) is allowed

    def test_unknown_search_method(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="knowledge_search"):
            self.config(tmp_path, "agent:\n  knowledge_search: vectors\n")


class TestReview:
    """ADR 0033: a reviewer model, a switch, and whether a source's rows may be shown."""

    REVIEWER = """
  - id: reviewer
    provider: openai_compatible
    base_url: https://example.invalid/v1
    model: r
    data_use: no_training
"""

    def config(
        self, tmp_path: Path, policy: str = "public", data_use: str = "no_training", extra: str = ""
    ) -> Config:
        text = VALID.replace("data_policy: public", f"data_policy: {policy}")
        reviewer = self.REVIEWER.replace("no_training", data_use).rstrip()
        text = text.replace("chain: [local]", f"{reviewer}\nchain: [local]")
        return load_config(write(tmp_path, text + "review:\n  model: reviewer\n" + extra))

    def test_off_by_default_and_no_review_section(self, tmp_path: Path) -> None:
        config = load_config(write(tmp_path, VALID))
        assert config.agent.review is False
        assert config.review is None
        assert config.reviewer_for(config.data_source("superhero")) is None

    def test_the_reviewer_is_one_of_the_models_and_need_not_be_in_the_chain(
        self, tmp_path: Path
    ) -> None:
        config = self.config(tmp_path, extra="agent:\n  review: true\n")
        reviewer = config.reviewer_for(config.data_source("superhero"))
        assert reviewer is not None and reviewer.id == "reviewer"
        assert config.chain == ("local",)

    def test_an_unknown_reviewer_model_is_an_error(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match=r"review\.model"):
            load_config(write(tmp_path, VALID + "review:\n  model: nobody\n"))

    def test_switching_it_on_needs_a_review_section(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="review section"):
            load_config(write(tmp_path, VALID + "agent:\n  review: true\n"))

    @pytest.mark.parametrize(
        ("policy", "data_use", "allowed"),
        [
            ("public", "may_train", True),
            ("private", "may_train", False),
            ("private", "no_training", True),
        ],
    )
    def test_the_data_policy_decides_whether_a_source_may_use_it(
        self, tmp_path: Path, policy: str, data_use: str, allowed: bool
    ) -> None:
        config = self.config(tmp_path, policy, data_use)
        assert (config.reviewer_for(config.data_source("superhero")) is not None) is allowed  # S21

    @pytest.mark.parametrize(
        ("policy", "setting", "shown"),
        [
            ("public", "", True),
            ("private", "", False),  # S33
            ("private", "    review_rows: true\n", True),
            ("public", "    review_rows: false\n", False),
        ],
    )
    def test_rows_are_shown_for_public_sources_unless_set(
        self, tmp_path: Path, policy: str, setting: str, shown: bool
    ) -> None:
        text = VALID.replace("data_policy: public", f"data_policy: {policy}") + setting
        config = load_config(write(tmp_path, text))
        assert config.review_rows_allowed(config.data_source("superhero")) is shown
