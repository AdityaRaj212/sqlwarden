from pathlib import Path

import pytest

from sqlwarden.config import ConfigError, load_config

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
        assert routing.max_model_calls == 8
        assert routing.max_paid_calls == 3
        assert routing.deadline_seconds == 300
        assert routing.cool_down_seconds == 60

    def test_routing_limits_are_bounded(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="max_model_calls"):
            load_config(write(tmp_path, VALID + "routing:\n  max_model_calls: 0\n"))
        text = VALID + "routing:\n  deadline_seconds: null\n  max_paid_calls: 0\n"
        routing = load_config(write(tmp_path, text)).routing
        assert (routing.deadline_seconds, routing.max_paid_calls) == (None, 0)
