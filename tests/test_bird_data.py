"""Checks on the loaded BIRD database (scripts/bird_load.sh)."""

import subprocess
import sys
from pathlib import Path

import psycopg
import pytest

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = ROOT / "data" / "bird" / "mini_dev_postgresql.jsonl"
SQLITE_QUESTIONS = ROOT / "data" / "bird" / "mini_dev_sqlite.jsonl"

pytestmark = [
    pytest.mark.bird,
    pytest.mark.db,
    pytest.mark.skipif(
        not QUESTIONS.exists(), reason="BIRD not downloaded (scripts/bird_fetch.py)"
    ),
]


def test_database_time_zone_matches_the_dump(bird_dsn: str) -> None:
    # The dump's timestamps carry a +08 offset; in UTC two gold answers change.
    with psycopg.connect(bird_dsn) as conn:
        row = conn.execute("SHOW TimeZone").fetchone()
    assert row == ("Asia/Shanghai",)


@pytest.mark.skipif(
    not SQLITE_QUESTIONS.exists(), reason="SQLite data not downloaded (bird_fetch.py --sqlite)"
)
def test_every_gold_answer_matches_sqlite(bird_dsn: str) -> None:
    # The only variable argument is the test database DSN from the environment.
    result = subprocess.run(  # noqa: S603
        [sys.executable, "scripts/bird_compare_dialects.py", bird_dsn],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
