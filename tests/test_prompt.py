import pytest

from sqlwarden.prompt import build_prompt, extract_sql


def test_prompt_contains_schema_question_and_hint() -> None:
    prompt = build_prompt("CREATE TABLE t (\n  id integer\n);", "How many?", "count rows")
    assert "CREATE TABLE t" in prompt
    assert "Question: How many?" in prompt
    assert "Hint: count rows" in prompt


def test_prompt_without_hint() -> None:
    assert "Hint:" not in build_prompt("schema", "How many?")


@pytest.mark.parametrize(
    ("reply", "sql"),
    [
        ("```sql\nSELECT 1\n```", "SELECT 1"),
        ("Here you go:\n```SQL\nSELECT 1\n```\nThis counts rows.", "SELECT 1"),
        ("```postgresql\nSELECT 1\n```", "SELECT 1"),
        ("```\nSELECT 1\n```", "SELECT 1"),
        ("```sql SELECT 1```", "SELECT 1"),
        ("```sql\nSELECT 1\n```\n```sql\nDROP TABLE t\n```", "SELECT 1"),
        ("```sql\nSELECT 1", "SELECT 1"),
        ("  SELECT 1  ", "SELECT 1"),
        ("", ""),
    ],
)
def test_extract_sql(reply: str, sql: str) -> None:
    assert extract_sql(reply) == sql
