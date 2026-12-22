"""The evaluation runner end to end on the test schema, with a fake model (plan M3).

Each question goes through the same ask() and safety pipeline as the command line; gold
SQL runs on its own trusted connection. Records are written one per line as each
question finishes, which is what makes a run resumable.
"""

import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar

import psycopg
import pytest

from sqlwarden.audit import RequestRecord
from sqlwarden.config import AgentSettings, Config, DataSourceConfig, Limits, ModelConfig
from sqlwarden.evaluation.dataset import BirdQuestion
from sqlwarden.evaluation.runner import (
    Hints,
    RetryPolicy,
    RunStopped,
    agent_answers,
    baseline_answers,
    chain_answers,
    evaluate,
    load_records,
    prepare_run,
)
from sqlwarden.evaluation.summary import summarize
from sqlwarden.executor import connect
from sqlwarden.knowledge import Entry
from sqlwarden.providers.base import (
    ProviderConfigError,
    ProviderError,
    ProviderRateLimited,
    ProviderUnavailable,
)
from sqlwarden.providers.fake import FakeProvider
from sqlwarden.router import Router
from tests.audit_fakes import RecordingAudit
from tests.conftest import TEST_SCHEMA

DSN_ENV = "SQLWARDEN_TEST_READER_DSN"
# A small row limit for predictions, so truncation can be shown on the 3-row table.
LIMITS = Limits(row_limit=2, statement_timeout_ms=30_000)


def make_config() -> Config:
    return Config(
        models=(ModelConfig(id="eval", provider="ollama", model="m", data_use="local"),),
        chain=("eval",),
        data_sources=(
            DataSourceConfig.model_validate(
                {
                    "name": "shop",
                    "dsn_env": DSN_ENV,
                    "schema": TEST_SCHEMA,
                    "tables": ("items", "big"),
                    "data_policy": "public",
                    "limits": LIMITS.model_dump(),
                }
            ),
        ),
    )


def baseline(provider: FakeProvider, audit: RecordingAudit | None = None) -> Any:
    return baseline_answers(make_config(), provider, audit or RecordingAudit())


def q(qid: int, gold: str, difficulty: str = "simple") -> BirdQuestion:
    return BirdQuestion(qid, "shop", f"question {qid}", None, gold, difficulty)


def fenced(sql: str) -> str:
    return f"Here it is:\n```sql\n{sql}\n```"


# Gold SQL names the test schema: BIRD's tables are in public, these are not.
TWO_NAMES = f"SELECT name FROM {TEST_SCHEMA}.items WHERE id <= 2"
ALL_NAMES = f"SELECT name FROM {TEST_SCHEMA}.items"
QUESTIONS = [
    q(1, TWO_NAMES),
    q(2, TWO_NAMES),
    q(3, ALL_NAMES, "moderate"),
    q(4, TWO_NAMES, "moderate"),
    q(5, ALL_NAMES, "challenging"),
    q(6, TWO_NAMES, "challenging"),
    q(7, TWO_NAMES, "challenging"),
    q(8, f"SELECT count(*) FROM {TEST_SCHEMA}.big", "challenging"),
    q(9, f"SELECT no_such_column FROM {TEST_SCHEMA}.items", "challenging"),
]
REPLIES: list[str | ProviderError] = [
    fenced("SELECT name FROM items WHERE id < 3 ORDER BY name DESC"),  # 1 correct
    fenced("SELECT name FROM items WHERE id = 1"),  # 2 wrong rows
    fenced("DELETE FROM items"),  # 3 rejected
    fenced("SELECT id, name FROM items WHERE id <= 2"),  # 4 wrong columns
    fenced("SELECT name FROM items"),  # 5 truncated at row_limit 2
    ProviderConfigError("eval: HTTP 400: prompt too long"),  # 6 model error
    fenced("SELECT nope FROM items"),  # 7 database error
    fenced("SELECT count(*) FROM big a, big b"),  # 8 cost limit
    fenced("SELECT name FROM items WHERE id <= 2"),  # 9 gold fails
]
EXPECTED = [
    (1, "correct"),
    (2, "wrong_rows"),
    (3, "rejected"),
    (4, "wrong_columns"),
    (5, "truncated"),
    (6, "model_error"),
    (7, "database_error"),
    (8, "cost_limit"),
    (9, "gold_failed"),
]


@pytest.fixture
def env(reader_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(DSN_ENV, reader_dsn)


@pytest.fixture
def gold(reader_dsn: str) -> Iterator[psycopg.Connection]:
    with connect(reader_dsn) as conn:
        yield conn


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def read_lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.mark.db
@pytest.mark.usefixtures("env")
class TestRun:
    def test_every_outcome_is_recorded(self, gold: psycopg.Connection, tmp_path: Path) -> None:
        records = tmp_path / "records.jsonl"
        audit = RecordingAudit()
        evaluate(QUESTIONS, baseline(FakeProvider(REPLIES, "eval"), audit), gold, records)

        lines = read_lines(records)
        assert [(r["question_id"], r["outcome"]) for r in lines] == EXPECTED
        assert [r["correct"] for r in lines] == [True] + [False] * 8
        first = lines[0]
        assert first["model_reply"].startswith("Here it is:")  # raw reply kept
        assert first["sql_from_model"] == "SELECT name FROM items WHERE id < 3 ORDER BY name DESC"
        assert first["sql_executed"].startswith("SELECT name FROM sqlwarden_test.items")
        assert first["gold_sql"] == TWO_NAMES
        assert (first["predicted_rows"], first["gold_rows"]) == (2, 2)
        assert first["model_tries"] == 1
        by_id = {r["question_id"]: r for r in lines}
        assert by_id[3]["rejection_reason"] == "not_a_query"
        assert by_id[6]["failure_message"] == "eval: HTTP 400: prompt too long"
        assert by_id[6]["sql_from_model"] is None
        assert by_id[8]["estimated_cost"] > LIMITS.max_cost
        assert by_id[9]["gold_failure"] == "database_error"

        # Every question that reached the model went through the audited pipeline.
        requests = [r for r in audit.records if isinstance(r, RequestRecord)]
        assert len(requests) == 9
        assert {r.entry_point for r in requests} == {"evaluation"}

    def test_summary(self, gold: psycopg.Connection, tmp_path: Path) -> None:
        records = tmp_path / "records.jsonl"
        evaluate(QUESTIONS, baseline(FakeProvider(REPLIES, "eval")), gold, records)
        summary = summarize(load_records(records).values(), [x.question_id for x in QUESTIONS])
        assert summary["complete"] is True
        assert (summary["questions"], summary["finished"], summary["correct"]) == (9, 9, 1)
        assert summary["by_difficulty"]["simple"] == {"questions": 2, "correct": 1}
        assert summary["by_difficulty"]["challenging"] == {"questions": 5, "correct": 0}
        assert summary["outcomes"]["rejected"] == 1
        assert summary["rejection_reasons"] == {"not_a_query": 1}
        assert summary["gold_failed"] == [9]

    def test_an_interrupted_run_resumes_without_repeating(
        self, gold: psycopg.Connection, tmp_path: Path
    ) -> None:
        records = tmp_path / "records.jsonl"
        down = ProviderUnavailable("eval: cannot reach the model")
        first = FakeProvider([*REPLIES[:2], down, down, down], "eval")
        sleeps = Sleeps()
        with pytest.raises(RunStopped, match="question 3"):
            evaluate(
                QUESTIONS,
                baseline(first),
                gold,
                records,
                retry=RetryPolicy(delays_s=(1.0, 2.0)),
                sleep=sleeps,
            )
        assert sleeps.calls == [1.0, 2.0]  # two waits, then three tries in all
        assert [r["question_id"] for r in read_lines(records)] == [1, 2]

        second = FakeProvider(REPLIES[2:], "eval")
        evaluate(QUESTIONS, baseline(second), gold, records)
        assert len(second.prompts) == 7  # questions 1 and 2 were not asked again
        assert [r["question_id"] for r in read_lines(records)] == list(range(1, 10))

    def test_a_retry_that_succeeds_is_counted(
        self, gold: psycopg.Connection, tmp_path: Path
    ) -> None:
        records = tmp_path / "records.jsonl"
        provider = FakeProvider([ProviderUnavailable("busy"), REPLIES[0]], "eval")
        sleeps = Sleeps()
        evaluate(
            QUESTIONS[:1],
            baseline(provider),
            gold,
            records,
            retry=RetryPolicy(delays_s=(5.0,)),
            sleep=sleeps,
        )
        (record,) = read_lines(records)
        assert (record["outcome"], record["model_tries"]) == ("correct", 2)
        assert sleeps.calls == [5.0]

    def test_audit_log_down_stops_the_run_and_records_nothing(
        self, gold: psycopg.Connection, tmp_path: Path
    ) -> None:
        records = tmp_path / "records.jsonl"
        provider = FakeProvider(REPLIES, "eval")
        with pytest.raises(RunStopped, match="audit"):
            evaluate(QUESTIONS, baseline(provider, RecordingAudit(1)), gold, records)
        assert provider.prompts == []
        assert load_records(records) == {}


class TestRecordsFile:
    def test_a_half_written_last_line_is_dropped(self, tmp_path: Path) -> None:
        path = tmp_path / "records.jsonl"
        path.write_text('{"question_id": 1, "correct": true}\n{"question_id": 2, "corr')
        with pytest.warns(UserWarning, match="half-written"):
            assert list(load_records(path)) == [1]
        # The file is repaired, so the next append starts on a clean line.
        assert path.read_text() == '{"question_id": 1, "correct": true}\n'

    def test_a_damaged_line_before_the_end_is_an_error(self, tmp_path: Path) -> None:
        path = tmp_path / "records.jsonl"
        path.write_text('{"question_id": 1}\nnot json\n{"question_id": 3}\n')
        with pytest.raises(ValueError, match="line 2"):
            load_records(path)


class TestPrepareRun:
    IDENTITY: ClassVar[dict[str, Any]] = {"model": {"digest": "abc"}, "question_ids": [1, 2]}

    def test_a_new_run_records_identity_and_session(self, tmp_path: Path) -> None:
        prepare_run(tmp_path / "run", self.IDENTITY, {"git_commit": "1"})
        saved = json.loads((tmp_path / "run" / "run.json").read_text())
        assert saved == {"identity": self.IDENTITY, "sessions": [{"git_commit": "1"}]}

    def test_resuming_with_the_same_identity_adds_a_session(self, tmp_path: Path) -> None:
        prepare_run(tmp_path, self.IDENTITY, {"git_commit": "1"})
        prepare_run(tmp_path, self.IDENTITY, {"git_commit": "2"})
        saved = json.loads((tmp_path / "run.json").read_text())
        assert saved["sessions"] == [{"git_commit": "1"}, {"git_commit": "2"}]

    def test_resuming_with_a_different_identity_is_refused(self, tmp_path: Path) -> None:
        prepare_run(tmp_path, self.IDENTITY, {})
        changed = {"model": {"digest": "xyz"}, "question_ids": [1, 2]}
        with pytest.raises(RunStopped, match="model"):
            prepare_run(tmp_path, changed, {})


def test_summary_of_an_unfinished_run() -> None:
    records = [
        {"question_id": 1, "db_id": "a", "difficulty": "simple", "outcome": "correct",
         "correct": True, "input_tokens": 10, "output_tokens": 5, "model_ms": 100,
         "model_output_truncated": False, "rejection_reason": None},
    ]  # fmt: skip
    summary = summarize(records, [1, 2])
    assert summary["complete"] is False
    assert summary["missing"] == [2]
    assert (summary["finished"], summary["correct"]) == (1, 1)


def test_summary_of_agent_records() -> None:
    def rec(qid: int, correct: bool, attempts: int, **fields: Any) -> dict[str, Any]:
        return {
            "question_id": qid, "db_id": "a", "difficulty": "simple",
            "outcome": "correct" if correct else "wrong_rows", "correct": correct,
            "gold_sql": "SELECT x FROM t", "sql_executed": "SELECT x FROM public.t",
            "attempts_used": attempts, "model_calls": attempts + 1,
            "calls": [{"prompt_chars": 300, "input_tokens": 100}], **fields,
        }  # fmt: skip

    records = [
        rec(1, True, 2, linked_tables=["t"], link_fallback=None, widened_at=2),
        rec(2, False, 3, linked_tables=["u"], link_fallback=None, stop_reason="attempt_limit"),
        rec(
            3, True, 1, linked_tables=["t", "u"], link_fallback="empty", context_dropped=["samples"]
        ),
    ]
    summary = summarize(records, [1, 2, 3])
    assert summary["failure_categories"] == {"correct": 2, "wrong_rows": 1}
    assert summary["attempts_used"] == {"2": 1, "3": 1, "1": 1}
    assert summary["correct_after_repair"] == 1
    assert summary["stop_reasons"] == {"attempt_limit": 1}
    assert summary["linking"] == {
        "questions": 3, "fallbacks": {"empty": 1}, "gold_tables_covered": 2,
        "gold_tables_unknown": 0, "widened": 1,
    }  # fmt: skip
    assert summary["context_dropped"] == {"samples": 1}
    assert summary["chars_per_token"]["min"] == 3.0


def test_summary_shape_of_wrong_rows() -> None:
    def rec(qid: int, outcome: str, predicted: int | None, gold: int) -> dict[str, Any]:
        return {
            "question_id": qid, "db_id": "a", "difficulty": "simple", "outcome": outcome,
            "correct": outcome == "correct", "predicted_rows": predicted, "gold_rows": gold,
        }  # fmt: skip

    records = [
        rec(1, "wrong_rows", 3, 3),
        rec(2, "wrong_rows", 0, 4),
        rec(3, "wrong_rows", 7, 2),
        rec(4, "correct", 3, 3),
        rec(5, "database_error", None, 1),
    ]
    assert summarize(records, [1, 2, 3, 4, 5])["wrong_rows_shape"] == {
        "questions": 3, "same_row_count_as_gold": 1, "zero_rows": 1,
    }  # fmt: skip


@pytest.mark.db
@pytest.mark.usefixtures("env")
def test_agent_records_every_call_and_attempt(gold: psycopg.Connection, tmp_path: Path) -> None:
    from tests.test_agent import make_config as agent_config
    from tests.test_agent import make_layer

    count = f"SELECT count(*) FROM {TEST_SCHEMA}.orders"
    names = f"SELECT name FROM {TEST_SCHEMA}.customers"
    questions = [
        BirdQuestion(1, "shop", "how many?", None, count, "simple"),
        BirdQuestion(2, "shop", "names?", None, names, "simple"),
    ]
    provider = FakeProvider(
        [
            '["orders"]',
            fenced("SELECT nope FROM orders"),
            fenced("SELECT count(*) FROM orders"),
            '["customers"]',
            fenced("SELECT name FROM customers"),
        ],
        "local",
    )
    answers = agent_answers(
        agent_config(), provider, RecordingAudit(), {"shop": make_layer()}, AgentSettings()
    )
    records = tmp_path / "records.jsonl"
    evaluate(questions, answers, gold, records)
    first, second = read_lines(records)
    assert (first["outcome"], first["attempts_used"], first["model_calls"]) == ("correct", 2, 3)
    assert [c["purpose"] for c in first["calls"]] == ["link", "generate", "repair"]
    assert first["attempts"][0]["failure_sqlstate"] == "42703"
    assert (first["linked_tables"], first["widened_at"]) == (["orders"], 2)
    assert first["sql_from_model"] == "SELECT count(*) FROM orders"  # the final attempt
    assert second["outcome"] == "correct" and second["attempts_used"] == 1


def test_summary_of_a_chain_run() -> None:
    # M5: which model answered each question, and how the requests moved along the chain.
    def rec(qid: int, model: str, route: list[dict[str, str]]) -> dict[str, Any]:
        return {
            "question_id": qid, "db_id": "a", "difficulty": "simple", "outcome": "correct",
            "correct": True, "model_id": model, "route": route,
        }  # fmt: skip

    left = {"model_id": "groq", "action": "left", "reason": "rate_limited", "detail": "429"}
    skip = {"model_id": "groq", "action": "skipped", "reason": "cool_down", "detail": ""}
    up = {"model_id": "gemini", "action": "escalated", "reason": "attempt_limit", "detail": ""}
    records = [rec(1, "groq", []), rec(2, "gemini", [left]), rec(3, "local", [skip, up])]
    summary = summarize(records, [1, 2, 3])
    assert summary["answered_by"] == {"groq": 1, "gemini": 1, "local": 1}
    assert summary["route"] == {
        "groq left rate_limited": 1, "groq skipped cool_down": 1,
        "gemini escalated attempt_limit": 1,
    }  # fmt: skip
    assert summary["escalated_questions"] == 1


@pytest.mark.db
@pytest.mark.usefixtures("env")
def test_chain_records_the_route(gold: psycopg.Connection, tmp_path: Path) -> None:
    from tests.test_agent import chain_config, make_layer

    config = chain_config()
    fakes = {
        "first": FakeProvider([ProviderRateLimited("429")], "first"),
        "second": FakeProvider([fenced("SELECT count(*) FROM orders")], "second"),
    }
    count = f"SELECT count(*) FROM {TEST_SCHEMA}.orders"
    answers = chain_answers(
        config, Router(config, lambda m: fakes[m.id]), RecordingAudit(),
        {"shop": make_layer()}, AgentSettings(linking=False),
    )  # fmt: skip
    records = tmp_path / "records.jsonl"
    evaluate([BirdQuestion(1, "shop", "how many?", None, count, "simple")], answers, gold, records)
    (record,) = read_lines(records)
    assert record["model_id"] == "second"
    assert [(n["model_id"], n["action"], n["reason"]) for n in record["route"]] == [
        ("first", "left", "rate_limited")
    ]


@pytest.mark.db
@pytest.mark.usefixtures("env")
@pytest.mark.parametrize(
    ("hints", "hint_shown", "knowledge_shown"),
    [("handed", True, False), ("none", False, False), ("retrieved", False, True)],
)
def test_hints_are_handed_over_left_out_or_retrieved(
    gold: psycopg.Connection, tmp_path: Path, hints: Hints, hint_shown: bool, knowledge_shown: bool
) -> None:
    # ADR 0035's runs A, B and C. The knowledge file holds the question's hint, as the
    # BIRD files made by scripts/bird_knowledge.py do; the setting itself stays off unless
    # the hints are retrieved.
    from tests.test_agent import chain_config, make_layer

    config = chain_config()
    provider = FakeProvider([fenced("SELECT count(*) FROM orders")], "first")
    layer = replace(make_layer(), knowledge=(Entry("Note 1", "shipped orders are status S"),))
    answers = chain_answers(
        config, Router(config, lambda m: provider), RecordingAudit(), {"shop": layer},
        AgentSettings(linking=False), hints=hints,
    )  # fmt: skip
    count = f"SELECT count(*) FROM {TEST_SCHEMA}.orders"
    question = BirdQuestion(
        1, "shop", "how many orders?", "shipped orders are status S", count, "simple"
    )
    records = tmp_path / "records.jsonl"
    evaluate([question], answers, gold, records)
    (prompt,) = provider.prompts
    assert ("### Hint (untrusted" in prompt) == hint_shown
    assert ("### Business knowledge (untrusted" in prompt) == knowledge_shown
    (record,) = read_lines(records)
    assert record["knowledge"] == (["Note 1"] if knowledge_shown else [])


@pytest.mark.db
@pytest.mark.usefixtures("env")
@pytest.mark.parametrize(
    ("writer", "verdicts", "outcome", "reviewed_outcome"),
    [
        # Wrong, rejected, rewritten right: a wrong answer caught.
        (["SELECT count(*) FROM orders", "SELECT count(*) FROM orders WHERE status = 'shipped'"],
         ["reject", "accept"], "correct", "wrong_rows"),
        # Right, rejected, rewritten wrong: a right answer spoiled.
        (["SELECT count(*) FROM orders WHERE status = 'shipped'", "SELECT count(*) FROM orders"],
         ["reject", "accept"], "wrong_rows", "correct"),
    ],
)  # fmt: skip
def test_a_review_records_the_answer_before_and_after(
    gold: psycopg.Connection,
    tmp_path: Path,
    writer: list[str],
    verdicts: list[str],
    outcome: str,
    reviewed_outcome: str,
) -> None:  # ADR 0033: wrong answers caught and right answers spoiled are both published
    from tests.test_agent import make_layer, review_config

    config = review_config()
    fakes = {
        "local": FakeProvider([fenced(s) for s in writer], "local"),
        "reviewer": FakeProvider([json.dumps({"verdict": v, "reason": v}) for v in verdicts],
                                 "reviewer"),
    }  # fmt: skip
    answers = chain_answers(
        config, Router(config, lambda m: fakes[m.id]), RecordingAudit(), {"shop": make_layer()},
        config.agent.model_copy(update={"linking": False}),
    )  # fmt: skip
    shipped = f"SELECT count(*) FROM {TEST_SCHEMA}.orders WHERE status = 'shipped'"
    records = tmp_path / "records.jsonl"
    evaluate([BirdQuestion(1, "shop", "shipped?", None, shipped, "simple")], answers, gold, records)
    (record,) = read_lines(records)
    assert (record["outcome"], record["reviewed_outcome"]) == (outcome, reviewed_outcome)
    assert record["review"]["verdicts"] == verdicts
    assert [c["purpose"] for c in record["calls"]] == ["generate", "review", "repair", "review"]


@pytest.mark.db
@pytest.mark.usefixtures("env")
def test_without_the_reviewer_nothing_is_recorded_about_it(
    gold: psycopg.Connection, tmp_path: Path
) -> None:
    from tests.test_agent import chain_config, make_layer

    config = chain_config()
    provider = FakeProvider([fenced("SELECT count(*) FROM orders")], "first")
    answers = chain_answers(
        config, Router(config, lambda m: provider), RecordingAudit(), {"shop": make_layer()},
        AgentSettings(linking=False),
    )  # fmt: skip
    count = f"SELECT count(*) FROM {TEST_SCHEMA}.orders"
    records = tmp_path / "records.jsonl"
    evaluate([BirdQuestion(1, "shop", "how many?", None, count, "simple")], answers, gold, records)
    (record,) = read_lines(records)
    assert (record["review"], record["reviewed_outcome"]) == (None, None)


def test_summary_counts_wrong_answers_caught_and_right_ones_spoiled() -> None:
    def rec(
        qid: int, before: str, correct: bool, verdicts: list[str], status: str
    ) -> dict[str, Any]:
        return {
            "question_id": qid, "db_id": "a", "difficulty": "simple",
            "outcome": "correct" if correct else "wrong_rows", "correct": correct,
            "reviewed_outcome": before, "review": {"verdicts": verdicts, "status": status},
        }  # fmt: skip

    records = [
        rec(1, "wrong_rows", True, ["reject", "accept"], "accepted"),  # caught
        rec(2, "correct", False, ["reject", "reject"], "rejected"),  # spoiled
        rec(3, "correct", True, ["accept"], "accepted"),
        rec(4, "wrong_rows", False, [], "not_reviewed"),
    ]
    assert summarize(records, [1, 2, 3, 4])["review"] == {
        "questions": 4, "first_accepted": 1, "first_rejected": 2, "not_reviewed": 1,
        "returned_with_doubt": 1, "wrong_caught": 1, "right_spoiled": 1,
    }  # fmt: skip
    assert summarize([rec(1, "correct", True, [], "x") | {"review": None}], [1])["review"] is None
