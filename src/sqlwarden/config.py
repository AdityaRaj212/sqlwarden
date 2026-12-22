"""Configuration file: models, the model chain and data sources (design section 5.1).

The file is trusted (written by the installing team). Secrets are not in it: a data
source names the environment variable that holds its connection string. Unknown keys are
errors, so a typo cannot silently fall back to a default.

Providers: `ollama` for local models (ADR 0017) and `openai_compatible` for every
hosted one, Gemini included (ADR 0024). API keys, like connection strings, are named by
environment variable and never stored in the file. M5 adds the data policy for private
sources (design 5.2) and the routing limits (design 5.3).

M4 adds the semantic layer's settings (design 4.2, ADR 0011): where the semantic files
are, which columns are never sampled or described, whether sample values are sent, and
the agent's switches (ADR 0005), which are also the evaluation's ablations.
"""

import hashlib
import os
from pathlib import Path
from typing import Literal

import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


class ConfigError(Exception):
    """The configuration cannot be used. The message says why."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ModelConfig(_Strict):
    id: str
    provider: Literal["ollama", "openai_compatible"]
    base_url: str = "http://127.0.0.1:11434"
    model: str
    data_use: Literal["may_train", "no_training", "local"]
    tier: Literal["free", "paid"] = "free"
    context_tokens: int = Field(8192, gt=0)
    max_output_tokens: int = Field(1024, gt=0)  # reasoning models spend some on thinking
    # None: not sent. Some hosted models reject one or both (ADR 0024).
    temperature: float | None = 0.0
    seed: int | None = 0
    timeout_seconds: float = Field(600.0, gt=0)
    api_key_env: str | None = None  # openai_compatible; None for a local server
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high"] | None = None
    # OpenRouter only: the hosts to use, in order, with no fallback to others. One model is
    # served by many hosts, some with compressed weights, so a run pins one (ADR 0025).
    openrouter_hosts: tuple[str, ...] = ()

    def api_key(self) -> str | None:
        """Read at call time: a missing key fails that model, not the whole chain."""
        return os.environ.get(self.api_key_env) if self.api_key_env else None


class EmbeddingConfig(_Strict):
    """The embedding model of hybrid knowledge search (ADR 0040): an OpenAI-compatible
    `/embeddings` endpoint. It sees questions and knowledge entries, so `data_use` puts
    it under each source's data policy, like a chat model (S21)."""

    base_url: str
    model: str
    data_use: Literal["may_train", "no_training", "local"]
    api_key_env: str | None = None  # None for a local server
    # Short: on a timeout the request goes on with keyword search.
    timeout_seconds: float = Field(10.0, gt=0)

    def api_key(self) -> str | None:
        return os.environ.get(self.api_key_env) if self.api_key_env else None


class ReviewConfig(_Strict):
    """The reviewer (ADR 0033): one of `models`, not necessarily in the chain. It sees the
    question, the SQL and, if the source allows it, a few result rows, so the source's data
    policy decides whether it may be used, as for the chat chain (S21)."""

    model: str


class Limits(_Strict):
    """Per-source execution limits (ADR 0008).

    Defaults chosen in M2 from runs/m2/calibration_summary.json, the tuning split's gold
    SQL (scripts/allowlist_calibrate.py; docs/verification.md, "Limits"):
    - max_cost: about 10x the most expensive gold query's estimate (197,775);
    - statement_timeout_ms: about 19x the slowest gold query (528 ms), room for less
      efficient model SQL and slower machines, while bounding a runaway query;
    - row_limit: over 3x the largest gold result (295 rows); evaluation uses its own;
    - max_result_bytes: row_limit rows of about 1 kB (largest gold result: 5,640 bytes).
    Not measured, chosen by reasoning: lock_timeout_ms (a read waits only behind
    exclusive locks, such as DDL), idle_in_transaction_timeout_ms and temp_file_limit_mb.
    """

    statement_timeout_ms: int = Field(10_000, gt=0)
    lock_timeout_ms: int = Field(1_000, gt=0)
    idle_in_transaction_timeout_ms: int = Field(60_000, gt=0)
    row_limit: int = Field(1_000, gt=0)
    temp_file_limit_mb: int = Field(1_024, gt=0)
    max_cost: float = Field(2_000_000.0, gt=0)  # planner cost units (EXPLAIN)
    max_result_bytes: int = Field(1_000_000, gt=0)


class DataSourceConfig(_Strict):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    name: str
    dsn_env: str
    db_schema: str = Field("public", alias="schema")
    # The tables queries may read (the allowlist's scope). The semantic files must
    # describe exactly these tables, or the source is disabled (ADR 0012).
    tables: tuple[str, ...] = Field(min_length=1)
    # "table.column": never sampled and left out of the semantic files. The role should
    # not be able to read them either (design 6); M6's safety check verifies that.
    exclude_columns: tuple[str, ...] = ()
    sample_values: bool = True  # this source's own switch (design 4.2)
    data_policy: Literal["private", "public"] = "private"
    allow_may_train: bool = False
    # Open to MCP clients (ADR 0031). Off by default, whatever the data policy: the rows
    # then go to the client's own model, which this file's policy does not control.
    mcp: bool = False
    # Whether the reviewer may see the first result rows (ADR 0033). None: yes for public
    # sources, no for private ones (S33).
    review_rows: bool | None = None
    limits: Limits = Limits()

    @model_validator(mode="after")
    def _check_excluded(self) -> DataSourceConfig:
        for entry in self.exclude_columns:
            table, dot, column = entry.partition(".")
            if not dot or not column or table not in self.tables:
                raise ValueError(
                    f"exclude_columns: {entry!r} must be table.column of a configured table"
                )
        return self

    def excluded(self, table: str, column: str) -> bool:
        return f"{table}.{column}" in self.exclude_columns

    def dsn(self) -> str:
        value = os.environ.get(self.dsn_env)
        if not value:
            raise ConfigError(
                f"data source {self.name!r}: environment variable {self.dsn_env} is not set"
            )
        return value


class AuditConfig(_Strict):
    """Where the audit log is written (ADR 0009). Without it, nothing runs."""

    dsn_env: str = "SQLWARDEN_AUDIT_DSN"

    def dsn(self) -> str:
        value = os.environ.get(self.dsn_env)
        if not value:
            raise ConfigError(
                f"audit log: environment variable {self.dsn_env} is not set; "
                "nothing runs without the audit log"
            )
        return value


class AgentSettings(_Strict):
    """The agent's switches (ADR 0005, 0012). Turning one off is an ablation (design 9)."""

    semantic: bool = True  # descriptions, keys and sample values; off: names and types only
    linking: bool = True  # pick tables first; off: the whole schema every time
    max_attempts: int = Field(3, ge=1, le=10)  # the first attempt and its repairs (F3)
    # Off by default: none showed a measurable difference on the M4b tuning runs, and
    # ADR 0018's rule then makes the simpler setting the default.
    values: bool = False  # stored values matching the question's words (ADR 0019)
    rules: bool = False  # five PostgreSQL rules in the prompt (ADR 0021)
    examples: bool = False  # three worked examples on the fixture schema (ADR 0021, 0022)
    # Search <source>.knowledge.md for each question and show what is found (ADR 0032).
    # On by the owner's decision (ADR 0040): on BIRD it made no measurable difference
    # (verification), but writing the file is the opt-in. No file, no change.
    knowledge: bool = True
    # hybrid: keyword and embedding rankings merged (ADR 0040); it falls back to keyword
    # search when no embedding model is allowed for the source or the call fails.
    knowledge_search: Literal["keyword", "hybrid"] = "hybrid"
    # At most this many entries: 5, chosen by the M10 search test (ADR 0032, verification).
    knowledge_entries: int = Field(5, ge=1, le=10)
    # Check each answer with the `review` model, with one extra round (ADR 0033). Off until
    # a run shows it measurably helps (ADR 0026's rule).
    review: bool = False


class RoutingSettings(_Strict):
    """Per-request limits and the cool-down of design 5.3 (F15, S17).

    Chosen by reasoning, not measured: 10 calls allow linking, three attempts on each of
    two models, and the reviewer's review, rewrite and second review (design-v2 section 6);
    the paid limit is the same, as every model may be paid; 300 s is about
    six times the 90th percentile of the local agent's model time per question in M4b
    (47.0 s, docs/verification.md). The deadline is checked before each call, so a call already
    running finishes within its own timeout. None switches the deadline off (evaluation).
    """

    max_model_calls: int = Field(10, ge=1)
    max_paid_calls: int = Field(10, ge=0)
    deadline_seconds: float | None = Field(300.0, gt=0)
    cool_down_seconds: float = Field(60.0, ge=0)  # unless the provider says how long


class Config(_Strict):
    models: tuple[ModelConfig, ...] = Field(min_length=1)
    chain: tuple[str, ...] = Field(min_length=1)
    data_sources: tuple[DataSourceConfig, ...] = Field(min_length=1)
    audit: AuditConfig = AuditConfig()
    agent: AgentSettings = AgentSettings()
    routing: RoutingSettings = RoutingSettings()
    embedding: EmbeddingConfig | None = None  # hybrid knowledge search (ADR 0040)
    review: ReviewConfig | None = None  # the reviewer model (ADR 0033)
    # Where <source>.generated.yaml and <source>.overrides.yaml are; relative paths are
    # relative to the configuration file.
    semantic_dir: Path = Path("semantic")
    # all: sample values for every source (the default, ADR 0011); public_only: only
    # for sources marked public.
    sample_values: Literal["all", "public_only"] = "all"

    @model_validator(mode="after")
    def _check_references(self) -> Config:
        model_ids = [m.id for m in self.models]
        if len(set(model_ids)) != len(model_ids):
            raise ValueError("model ids must be unique")
        unknown = [c for c in self.chain if c not in model_ids]
        if unknown:
            raise ValueError(f"chain names unknown models: {unknown}")
        names = [s.name for s in self.data_sources]
        if len(set(names)) != len(names):
            raise ValueError("data source names must be unique")
        if self.review is not None and self.review.model not in model_ids:
            raise ValueError(f"review.model names an unknown model: {self.review.model!r}")
        if self.agent.review and self.review is None:
            raise ValueError("agent.review needs a review section naming the reviewer model")
        return self

    def config_hash(self) -> str:
        """Recorded with every request, so a run can be tied to the settings it used.

        Without semantic_dir: where the files are is not a setting. Their content is
        hashed separately (sqlwarden.semantic.files_sha256).
        """
        settings = self.model_dump_json(by_alias=True, exclude={"semantic_dir"})
        return hashlib.sha256(settings.encode()).hexdigest()

    def samples_allowed(self, source: DataSourceConfig) -> bool:
        return source.sample_values and (
            self.sample_values == "all" or source.data_policy == "public"
        )

    def allowed_models(self, source: DataSourceConfig) -> tuple[ModelConfig, ...]:
        """The chain in order, without the models the source's data policy blocks.

        Design 5.2 (ADR 0011): a private source may use `local` and `no_training` models;
        `may_train` needs `data_policy: public` or the explicit `allow_may_train` opt-in.
        The router uses only this list, so fallback cannot reach a blocked model (S14).
        """
        chain = [self.model(model_id) for model_id in self.chain]
        return tuple(m for m in chain if self._allows(source, m.data_use))

    def embedding_for(self, source: DataSourceConfig) -> EmbeddingConfig | None:
        """The embedding model, if there is one and the source's policy allows it (S21):
        the same rule as for the chat chain. None means keyword search only."""
        embedding = self.embedding
        return embedding if embedding and self._allows(source, embedding.data_use) else None

    def reviewer_for(self, source: DataSourceConfig) -> ModelConfig | None:
        """The reviewer model, if there is one and the source's policy allows it (S21)."""
        if self.review is None:
            return None
        model = self.model(self.review.model)
        return model if self._allows(source, model.data_use) else None

    @staticmethod
    def review_rows_allowed(source: DataSourceConfig) -> bool:
        """Whether the reviewer may see result rows: the source's setting, or its policy."""
        if source.review_rows is not None:
            return source.review_rows
        return source.data_policy == "public"

    @staticmethod
    def _allows(source: DataSourceConfig, data_use: str) -> bool:
        may_train = source.data_policy == "public" or source.allow_may_train
        return may_train or data_use != "may_train"

    def model(self, model_id: str) -> ModelConfig:
        return next(m for m in self.models if m.id == model_id)

    def data_source(self, name: str) -> DataSourceConfig:
        for source in self.data_sources:
            if source.name == name:
                return source
        raise ConfigError(f"unknown data source {name!r}")


def load_config(path: Path) -> Config:
    try:
        raw = yaml.safe_load(path.read_text())
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from exc
    try:
        config = Config.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    if not config.semantic_dir.is_absolute():
        config = config.model_copy(update={"semantic_dir": path.parent / config.semantic_dir})
    return config
