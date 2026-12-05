"""Checks on the committed BIRD split file (data/splits/)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SPLIT_FILE = ROOT / "data" / "splits" / "bird_mini_dev_postgresql.json"
QUESTIONS = ROOT / "data" / "bird" / "mini_dev_postgresql.jsonl"


def load_split() -> dict[str, list[int]]:
    data: dict[str, list[int]] = json.loads(SPLIT_FILE.read_text())
    return data


def test_split_covers_ids_0_to_499_once() -> None:
    split = load_split()
    tuning, held_out = split["tuning"], split["held_out"]
    assert len(tuning) == 150
    assert len(held_out) == 350
    assert sorted(tuning + held_out) == list(range(500))


@pytest.mark.bird
@pytest.mark.skipif(not QUESTIONS.exists(), reason="BIRD not downloaded (scripts/bird_fetch.py)")
def test_split_regenerates_from_the_question_file() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/bird_split.py", "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
