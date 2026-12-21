"""The evaluation runs BIRD on the served configuration's models and settings (M5, ADR 0040)."""

import sys
from pathlib import Path

from sqlwarden.config import Config, DataSourceConfig, EmbeddingConfig, ModelConfig

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from evaluate import chain_bird_config, harness_identity  # noqa: E402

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
