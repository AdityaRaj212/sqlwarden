"""The evaluation runs BIRD on the served configuration's models and settings (M5, ADR 0040)."""

import argparse
import sys
from pathlib import Path

from sqlwarden.config import (
    AgentSettings,
    Config,
    DataSourceConfig,
    EmbeddingConfig,
    ModelConfig,
    ReviewConfig,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from evaluate import (  # noqa: E402
    STORE_KNOWLEDGE,
    STORE_QUESTIONS,
    chain_bird_config,
    harness_identity,
    store_problem,
)

from sqlwarden.evaluation.store_set import set_digest  # noqa: E402

MODEL = ModelConfig(id="m", provider="ollama", model="m", data_use="local")
SOURCE = DataSourceConfig.model_validate(
    {"name": "s", "dsn_env": "X", "tables": ["t"], "data_policy": "public"}
)
EMBEDDING = EmbeddingConfig(base_url="https://host/v1", model="emb-2", data_use="may_train")


def test_the_embedding_model_comes_with_the_chain(tmp_path: Path) -> None:
    bird = Config(models=(MODEL,), chain=("m",), data_sources=(SOURCE,), semantic_dir=tmp_path)
    served = Config(models=(MODEL,), chain=("m",), data_sources=(SOURCE,), embedding=EMBEDDING)
    config = chain_bird_config(bird, served)
    assert config.embedding == EMBEDDING
    assert harness_identity("agent", "none", config, chained=True)["embedding"] == (
        EMBEDDING.model_dump()
    )


def test_the_reviewer_comes_with_the_chain_and_is_in_the_identity(tmp_path: Path) -> None:
    reviewer = ModelConfig(id="r", provider="ollama", model="r", data_use="no_training")
    bird = Config(models=(MODEL,), chain=("m",), data_sources=(SOURCE,), semantic_dir=tmp_path)
    served = Config(
        models=(MODEL, reviewer), chain=("m",), data_sources=(SOURCE,),
        review=ReviewConfig(model="r"), agent=AgentSettings(review=True),
    )  # fmt: skip
    config = chain_bird_config(bird, served)
    assert config.review == ReviewConfig(model="r") and config.agent.review
    identity = harness_identity("agent", "none", config, chained=True)
    assert identity["review"] == {"model": "r"}
    assert [m["id"] for m in identity["models"]] == ["m", "r"]
    assert identity["agent_settings"]["review"] is True


def store_args(**changes: object) -> argparse.Namespace:
    values: dict[str, object] = {
        "chain": Path("c.yaml"), "run_id": "r", "held_out": False,
        "questions": None, "ablation": "none", "hints": "none",
    }  # fmt: skip
    return argparse.Namespace(**(values | changes))


def test_a_store_run_needs_the_served_agent_and_the_whole_set(tmp_path: Path) -> None:
    frozen = tmp_path / "FROZEN"
    assert "needs --chain" in str(store_problem(store_args(chain=None), frozen))
    assert "every question" in str(store_problem(store_args(questions="1,2"), frozen))
    assert "every question" in str(store_problem(store_args(held_out=True), frozen))
    assert "no hints" in str(store_problem(store_args(hints="handed"), frozen))


def test_a_store_run_needs_the_frozen_set(tmp_path: Path) -> None:
    frozen = tmp_path / "FROZEN"
    assert "not frozen" in str(store_problem(store_args(), frozen))
    frozen.write_text(set_digest(STORE_QUESTIONS, STORE_KNOWLEDGE) + "\n")
    assert store_problem(store_args(), frozen) is None
    assert store_problem(store_args(hints="retrieved"), frozen) is None
