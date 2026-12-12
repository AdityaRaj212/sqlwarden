"""Metrics for comparing models (ADR 0025)."""

from typing import Any

import pytest

from sqlwarden.evaluation.model_metrics import Price, exact_match, model_metrics


def test_exact_match_ignores_layout_case_and_schema() -> None:
    gold = "SELECT name FROM superhero WHERE id = 1"
    assert exact_match("select  NAME from public.superhero where id = 1;", gold)
    assert exact_match('SELECT "name" FROM superhero WHERE id = 1', gold) is False  # quoted
    assert not exact_match("SELECT name FROM superhero WHERE id = 2", gold)
    assert not exact_match("SELECT id, name FROM superhero WHERE id = 1", gold)


def test_exact_match_of_unparseable_or_missing_sql_is_false() -> None:
    assert exact_match("SELEC nonsense ((", "SELECT 1") is False
    assert exact_match(None, "SELECT 1") is False


def attempt(failure: str | None = None, executed: bool = True) -> dict[str, Any]:
    return {
        "sql_from_model": "SELECT 1",
        "sql_executed": "SELECT 1" if executed else None,
        "failure_kind": failure,
    }


def rec(qid: int, correct: bool, attempts: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    final = attempts[-1] if attempts else {}
    executed = bool(final) and final["sql_executed"] is not None and not final["failure_kind"]
    return {
        "question_id": qid, "correct": correct, "outcome": "correct" if correct else "wrong_rows",
        "gold_sql": "SELECT 1", "sql_from_model": final.get("sql_from_model"),
        "predicted_rows": 1 if executed else None, "attempts": attempts,
        "attempts_used": len(attempts), "input_tokens": 1000, "output_tokens": 100,
        "calls": [{"duration_ms": 500}, {"duration_ms": 1500}], "route": [],
    } | extra  # fmt: skip


RECORDS = [
    rec(1, True, [attempt()]),
    rec(2, False, [attempt("database_error"), attempt()]),
    rec(3, False, [attempt(executed=False), attempt(executed=False)]),  # rejected twice
    rec(4, False, [], outcome="model_error", input_tokens=None, output_tokens=None, calls=[]),
]


def test_accuracy_syntax_and_retries() -> None:
    m = model_metrics(RECORDS, [1, 2, 3, 4])
    assert (m["questions"], m["correct"], m["execution_accuracy"]) == (4, 1, 0.25)
    assert m["syntax_success"] == 0.5  # questions 1 and 2 end with SQL that ran
    assert m["syntax_success_first_attempt"] == 0.25  # only question 1
    assert m["exact_match"] == 0.75  # SELECT 1 matches gold on 1, 2, 3
    assert m["needed_another_attempt"] == 0.5  # questions 2 and 3
    assert m["mean_attempts"] == pytest.approx(5 / 4)
    assert m["model_errors"] == 1


def test_latency_and_tokens_from_the_records() -> None:
    m = model_metrics(RECORDS, [1, 2, 3, 4])
    assert m["latency_s"]["per_question_mean"] == 2.0  # questions with calls only
    assert m["latency_s"]["per_call_mean"] == 1.0
    assert m["tokens"] == {"input_mean": 1000, "output_mean": 100}


def test_latency_from_the_pacing_log_excludes_waits() -> None:
    log = [
        {"question_id": 1, "outcome": "ok", "call_ms": 3000, "waited_ms": 50000},
        {"question_id": 1, "outcome": "rate_limited", "call_ms": 100, "waited_ms": 0},
        {"question_id": 2, "outcome": "ok", "call_ms": 1000, "waited_ms": 0},
    ]
    m = model_metrics(RECORDS[:2], [1, 2], calls_log=log)
    assert m["latency_s"]["per_question_mean"] == 2.0  # 3 s and 1 s, ok calls only
    assert m["transport_retries_per_100_calls"] == 33.33
    assert m["waited_s_total"] == 50.0


def test_a_question_answered_again_after_a_stop_counts_once() -> None:
    log = [
        {"question_id": 1, "outcome": "start"},
        {"question_id": 1, "outcome": "ok", "call_ms": 9000, "waited_ms": 0},  # cut off
        {"question_id": 1, "outcome": "start"},  # resumed the next day
        {"question_id": 1, "outcome": "ok", "call_ms": 2000, "waited_ms": 0},
    ]
    m = model_metrics(RECORDS[:1], [1], calls_log=log)
    assert m["latency_s"]["per_question_mean"] == 2.0
    assert m["transport_retries_per_100_calls"] == 0


def test_only_the_given_questions_count() -> None:
    assert model_metrics(RECORDS, [1])["questions"] == 1
    with pytest.raises(ValueError, match="missing"):
        model_metrics(RECORDS, [1, 9])


def test_cost_for_150_questions_at_the_paid_price() -> None:
    m = model_metrics(RECORDS, [1, 2, 3], price=Price(input_per_m=1.0, output_per_m=2.0))
    # 1,000 in and 100 out a question: $0.0012 a question, $0.18 for 150.
    assert m["cost_150_usd"] == pytest.approx(0.18)
    assert model_metrics(RECORDS, [1])["cost_150_usd"] is None  # no price given
