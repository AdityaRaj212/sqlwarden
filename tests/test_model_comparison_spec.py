"""Rules for the candidates in scripts/model_comparison.yaml (ADR 0025).

The file is data, but a wrong entry spends money or another run's free quota, so the
rules that keep paid and free models apart are checked here.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from sqlwarden.config import ModelConfig

SPEC = Path(__file__).parents[1] / "scripts" / "model_comparison.yaml"
OPENROUTER = "https://openrouter.ai/api/v1"


def candidates() -> list[dict[str, Any]]:
    models: list[dict[str, Any]] = yaml.safe_load(SPEC.read_text())["models"]
    return models


def ids(models: list[dict[str, Any]]) -> list[str]:
    return [m["model"]["id"] for m in models]


def test_every_model_entry_is_valid() -> None:
    for c in candidates():
        ModelConfig.model_validate(c["model"])
    assert len(set(ids(candidates()))) == len(candidates())


PAID = [c for c in candidates() if c["model"].get("tier") == "paid"]
FREE_OPENROUTER = [c for c in candidates() if c["model"]["model"].endswith(":free")]


@pytest.mark.parametrize("c", PAID, ids=ids(PAID))
def test_paid_models_are_not_paced_against_a_free_daily_cap(c: dict[str, Any]) -> None:
    # A paid model has no daily request cap; counting it in the free models' quota group
    # would spend the free runs' 50 requests a day.
    assert c["pacing"].get("requests_per_day") is None
    assert c["pacing"].get("quota_group", "") != "openrouter-free"
    assert not c["model"]["model"].endswith(":free")
    assert c["model"]["api_key_env"].endswith("_PAID")  # the key with a spending limit


@pytest.mark.parametrize("c", FREE_OPENROUTER, ids=ids(FREE_OPENROUTER))
def test_free_openrouter_models_share_the_accounts_daily_cap(c: dict[str, Any]) -> None:
    assert c["model"].get("tier", "free") == "free"
    assert c["pacing"]["quota_group"] == "openrouter-free"
    assert c["pacing"]["requests_per_day"] == 50
    assert not c["model"]["api_key_env"].endswith("_PAID")


def test_there_are_paid_and_free_openrouter_candidates() -> None:
    # Guards the two tests above against passing on an empty list.
    assert PAID and FREE_OPENROUTER
    assert all(c["model"]["base_url"] == OPENROUTER for c in PAID + FREE_OPENROUTER)


# M9: the Bedrock candidates (ADR 0035, ADR 0037), in their own spec file so that the
# M5 runs and report are untouched.
SPEC_M9 = Path(__file__).parents[1] / "scripts" / "model_comparison_m9.yaml"
BEDROCK = "https://bedrock-mantle.us-east-1.api.aws/v1"


def test_m9_asks_the_same_stage_1_questions_against_the_same_reference() -> None:
    m5, m9 = yaml.safe_load(SPEC.read_text()), yaml.safe_load(SPEC_M9.read_text())
    assert m9["stage1"] == m5["stage1"]  # the same 40 questions as ADR 0025's trial
    assert m9["reference"] == m5["reference"]
    assert m9["runs"] == "runs/m9/models"  # never mixed with M5's runs or quota


def test_m9_compares_version_1s_first_model_with_its_exact_settings() -> None:
    # The owner's 150-question comparison includes version 1's first model, unchanged.
    m5 = {c["model"]["id"]: c for c in yaml.safe_load(SPEC.read_text())["models"]}
    m9 = {c["model"]["id"]: c for c in yaml.safe_load(SPEC_M9.read_text())["models"]}
    assert m9["deepseek-v4.1-flash-1017"]["model"] == m5["deepseek-v4.1-flash-1017"]["model"]


def test_m9_candidates_are_on_bedrock() -> None:
    models = [
        c
        for c in yaml.safe_load(SPEC_M9.read_text())["models"]
        if c["model"]["id"] != "deepseek-v4.1-flash-1017"  # version 1's model, for comparison
    ]
    assert {m["model"]["model"] for m in models} == {
        "deepseek.v3.2",
        "minimax.minimax-m2.5",
        "mistral.devstral-2-123b",
        "moonshotai.kimi-k2.5",
        "openai.gpt-oss-120b",
        "qwen.qwen3-coder-480b-a35b-instruct",
        "qwen.qwen3-coder-next",
        "qwen.qwen3-next-80b-a3b-instruct",
        "zai.glm-5",
    }
    for c in models:
        model = ModelConfig.model_validate(c["model"])
        assert model.base_url == BEDROCK
        assert model.api_key_env == "BEDROCK_API_KEY"
        assert model.tier == "paid"
        assert model.data_use == "no_training"  # ADR 0035: AWS does not train on prompts
        assert c["pacing"].get("requests_per_day") is None
        assert c["price"]["input_per_m"] > 0 and c["price"]["output_per_m"] > 0


def test_m9_candidates_get_the_same_prompt_budget() -> None:
    # Reasoning variants get more output room, but not at the prompt's expense.
    models = [
        ModelConfig.model_validate(c["model"])
        for c in yaml.safe_load(SPEC_M9.read_text())["models"]
    ]
    assert {m.context_tokens - m.max_output_tokens for m in models} == {18432 - 4096}
