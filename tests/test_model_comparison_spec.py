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
