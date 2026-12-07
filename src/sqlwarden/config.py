"""Configuration file: models, the model chain and data sources (design section 5.1).

The file is trusted (written by the installing team). Secrets are not in it: a data
source names the environment variable that holds its connection string. Unknown keys are
errors, so a typo cannot silently fall back to a default.

M1 supports what M1 uses: the `ollama` provider (ADR 0017) and data sources marked
`public`. M5 adds the other providers and the data policy for private sources.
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
    provider: Literal["ollama"]
    base_url: str = "http://127.0.0.1:11434"
    model: str
    data_use: Literal["may_train", "no_training", "local"]
    tier: Literal["free", "paid"] = "free"
    context_tokens: int = Field(8192, gt=0)
    max_output_tokens: int = Field(1024, gt=0)
    temperature: float = 0.0
    seed: int = 0
    timeout_seconds: float = Field(600.0, gt=0)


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
    # The tables the allowlist lets queries read. M4 moves this into the semantic layer.
    tables: tuple[str, ...] = Field(min_length=1)
    data_policy: Literal["private", "public"] = "private"
    allow_may_train: bool = False
    limits: Limits = Limits()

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


class Config(_Strict):
    models: tuple[ModelConfig, ...] = Field(min_length=1)
    chain: tuple[str, ...] = Field(min_length=1)
    data_sources: tuple[DataSourceConfig, ...] = Field(min_length=1)
    audit: AuditConfig = AuditConfig()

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
        return self

    def config_hash(self) -> str:
        """Recorded with every request, so a run can be tied to the settings it used."""
        return hashlib.sha256(self.model_dump_json(by_alias=True).encode()).hexdigest()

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
        return Config.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
