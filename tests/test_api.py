"""The HTTP API (F10, F18, S15, design 2 and 6): question in, answer and SQL out.

The app is built over the test database's read-only role and the test audit database,
with fake models, so these tests show the service layer and its error mapping; the
agent and the safety pipeline have their own tests.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
import yaml  # type: ignore[import-untyped]
from fastapi.testclient import TestClient

from sqlwarden.api import create_app
from sqlwarden.cli import main
from sqlwarden.config import ModelConfig, load_config
from sqlwarden.providers.base import Completion, Provider, ProviderError
from sqlwarden.providers.fake import FakeProvider
from sqlwarden.retry import KEY_ENV, Signer
from tests.conftest import TEST_SCHEMA

DSN_ENV = "SQLWARDEN_TEST_READER_DSN"
OWNER_ENV = "SQLWARDEN_TEST_OWNER_DSN"
AUDIT_ENV = "SQLWARDEN_TEST_AUDIT_DSN"


def write_config(tmp_path: Path) -> Path:
    """Two sources on the same tables: `test` (the read-only role) and `broken` (the
    tables' owner, which the safety check refuses)."""
    path = tmp_path / "sqlwarden.yaml"
    path.write_text(
        f"""
models:
  - id: local
    provider: ollama
    model: m
    data_use: local
  - id: second
    provider: ollama
    model: m2
    data_use: local
chain: [local, second]
data_sources:
  - name: test
    dsn_env: {DSN_ENV}
    schema: {TEST_SCHEMA}
    tables: [items]
    data_policy: public
  - name: broken
    dsn_env: {OWNER_ENV}
    schema: {TEST_SCHEMA}
    tables: [items]
    data_policy: public
audit:
  dsn_env: {AUDIT_ENV}
"""
    )
    return path


def fake(*replies: str) -> Callable[[ModelConfig], Provider]:
    return lambda config: FakeProvider(list(replies), model_id=config.id)


@pytest.fixture
def config_path(
    tmp_path: Path,
    reader_dsn: str,
    owner_dsn: str,
    audit_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    monkeypatch.setenv(DSN_ENV, reader_dsn)
    monkeypatch.setenv(OWNER_ENV, owner_dsn)
    monkeypatch.setenv(AUDIT_ENV, audit_dsn)
    path = write_config(tmp_path)
    assert main(["init", "test", "--config", str(path)]) == 0
    # The owner's semantic files: the same tables, so only its privileges are wrong.
    semantic = tmp_path / "semantic"
    for kind in ("generated.yaml", "overrides.yaml", "values.json"):
        if (semantic / f"test.{kind}").exists():
            text = (semantic / f"test.{kind}").read_text()
            (semantic / f"broken.{kind}").write_text(text.replace("source: test", "source: broken"))
    return path


SIGNER = Signer(b"test-retry-key-" * 3)


def client(path: Path, *replies: str) -> TestClient:
    app = create_app(load_config(path), provider_factory=fake(*replies), signer=SIGNER)
    return TestClient(app)


@pytest.mark.db
def test_ask_returns_the_sql_and_rows(config_path: Path) -> None:
    api = client(config_path, '["items"]', "SELECT id, name FROM items ORDER BY id")
    response = api.post("/v1/ask", json={"source": "test", "question": "names?"})
    assert response.status_code == 200
    body = response.json()
    assert body["outcome"] == "rows"
    assert body["model"] == "local"
    assert body["columns"] == ["id", "name"]
    assert body["rows"] == [[1, "apple"], [2, "pear"], [3, "plum"]]
    assert body["row_count"] == 3
    assert body["truncated"] is False
    assert "sqlwarden_test" in body["sql"]
    assert body["rejection"] is None
    assert body["linking"] == {"tables": ["items"], "fallback": None}
    assert body["tables_read"] == ["items"]


@pytest.mark.db
def test_rows_that_come_from_no_table_are_marked(config_path: Path) -> None:
    api = client(config_path, '["items"]', "SELECT 'I will not do that' AS message")
    body = api.post("/v1/ask", json={"source": "test", "question": "drop it"}).json()
    assert body["outcome"] == "rows"
    assert body["tables_read"] == []


@pytest.mark.db
def test_a_rejection_is_an_answer_with_its_reason(
    config_path: Path, audit_admin: psycopg.Connection
) -> None:
    api = client(config_path, '["items"]', "DELETE FROM items")
    response = api.post("/v1/ask", json={"source": "test", "question": "remove them"})
    assert response.status_code == 200
    body = response.json()
    assert body["outcome"] == "rejected"
    assert body["rejection"]["reason"]
    assert body["rows"] is None
    entry = audit_admin.execute(
        "SELECT entry_point FROM audit_request WHERE request_id = %s", (body["request_id"],)
    ).fetchone()
    assert entry == ("api",)


@pytest.mark.db
@pytest.mark.parametrize("field", ["model", "dsn", "data_policy", "chain", "limits"])
def test_a_request_cannot_choose_settings(config_path: Path, field: str) -> None:
    # S15, F18: anything but the source name, the question and the hint is refused.
    api = client(config_path, '["items"]', "SELECT 1")
    response = api.post("/v1/ask", json={"source": "test", "question": "q", field: "x"})
    assert response.status_code == 422


@pytest.mark.db
def test_an_unknown_source_is_404(config_path: Path) -> None:
    response = client(config_path).post("/v1/ask", json={"source": "nope", "question": "q"})
    assert response.status_code == 404


@pytest.mark.db
def test_a_refused_source_is_unavailable_and_the_others_keep_working(
    config_path: Path,
) -> None:
    api = client(config_path, '["items"]', "SELECT count(*) FROM items")
    refused = api.post("/v1/ask", json={"source": "broken", "question": "q"})
    assert refused.status_code == 409
    assert "safety check" in refused.json()["detail"]
    assert api.post("/v1/ask", json={"source": "test", "question": "q"}).status_code == 200


@pytest.mark.db
def test_sources_lists_each_status_without_connection_details(config_path: Path) -> None:
    body = client(config_path).get("/v1/sources").json()
    by_name = {s["name"]: s for s in body}
    assert by_name["test"]["usable"] is True
    assert by_name["broken"]["usable"] is False
    assert by_name["broken"]["problems"]
    assert "dsn" not in str(body).lower()
    assert "postgresql://" not in str(body)


@pytest.mark.db
def test_health(config_path: Path) -> None:
    body = client(config_path).get("/v1/health").json()
    assert body == {"status": "ok", "usable_sources": 1, "refused_sources": 1}


@pytest.mark.db
def test_the_audit_log_down_means_nothing_runs(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = client(config_path, '["items"]', "SELECT 1")
    monkeypatch.setenv(AUDIT_ENV, "postgresql://nobody@127.0.0.1:1/none")
    response = api.post("/v1/ask", json={"source": "test", "question": "q"})
    assert response.status_code == 503
    assert "audit" in response.json()["detail"]


@pytest.mark.db
def test_no_model_left_is_a_bad_gateway(config_path: Path) -> None:
    def failing(config: ModelConfig) -> Provider:
        return FakeProvider([ProviderError("model error")], model_id=config.id)

    api = TestClient(create_app(load_config(config_path), failing, signer=SIGNER))
    response = api.post("/v1/ask", json={"source": "test", "question": "q"})
    assert response.status_code == 502


# --- User retry (ADR 0029) -------------------------------------------------------------


@pytest.mark.db
def test_a_retry_asks_the_same_question_on_the_next_model(
    config_path: Path, audit_admin: psycopg.Connection
) -> None:
    # Each model has its own fake with the same replies: link, then SQL.
    api = client(config_path, '["items"]', "SELECT count(*) FROM items")
    first = api.post("/v1/ask", json={"source": "test", "question": "how many?"}).json()
    assert first["model"] == "local"
    assert first["retry_of"] is None
    again = api.post("/v1/retry", json={"token": first["retry_token"]})
    assert again.status_code == 200
    body = again.json()
    assert body["model"] == "second"
    assert body["retry_of"] == first["request_id"]
    assert body["request_id"] != first["request_id"]
    assert body["route"][0]["action"] == "started"
    row = audit_admin.execute(
        "SELECT question, retry_of::text FROM audit_request WHERE request_id = %s",
        (body["request_id"],),
    ).fetchone()
    assert row == ("how many?", first["request_id"])


@pytest.mark.db
def test_a_retry_past_the_last_model_asks_it_again(config_path: Path) -> None:
    api = client(config_path, '["items"]', "SELECT 1", '["items"]', "SELECT 2")
    first = api.post("/v1/ask", json={"source": "test", "question": "q"}).json()
    second = api.post("/v1/retry", json={"token": first["retry_token"]}).json()
    third = api.post("/v1/retry", json={"token": second["retry_token"]}).json()
    assert [first["model"], second["model"], third["model"]] == ["local", "second", "second"]
    assert third["retry_of"] == second["request_id"]


@pytest.mark.db
def test_a_changed_or_foreign_token_is_refused(config_path: Path) -> None:
    api = client(config_path, '["items"]', "SELECT 1")
    token = api.post("/v1/ask", json={"source": "test", "question": "q"}).json()["retry_token"]
    body, mac = token.split(".")
    changed = body[:-2] + ("AA" if body[-2:] != "AA" else "BB") + "." + mac
    foreign = Signer(b"another-key-" * 3).issue(uuid4(), "test", "q", None, "local")
    for bad in (changed, foreign, "garbage"):
        response = api.post("/v1/retry", json={"token": bad})
        assert response.status_code == 400
        assert "not recognised" in response.json()["detail"]


@pytest.mark.db
@pytest.mark.parametrize("field", ["model", "question", "source"])
def test_a_retry_carries_only_the_token(config_path: Path, field: str) -> None:
    # The question and source come from the signed token; a model can never be named.
    token = SIGNER.issue(uuid4(), "test", "q", None, "local")
    response = client(config_path).post("/v1/retry", json={"token": token, field: "x"})
    assert response.status_code == 422


@pytest.mark.db
def test_a_retry_of_a_refused_or_removed_source_is_not_served(config_path: Path) -> None:
    api = client(config_path)
    refused = SIGNER.issue(uuid4(), "broken", "q", None, "local")
    assert api.post("/v1/retry", json={"token": refused}).status_code == 409
    removed = SIGNER.issue(uuid4(), "gone", "q", None, "local")
    assert api.post("/v1/retry", json={"token": removed}).status_code == 404


@pytest.mark.db
def test_without_a_key_the_server_makes_one_and_says_so(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv(KEY_ENV, raising=False)
    create_app(load_config(config_path), provider_factory=fake())
    assert KEY_ENV in caplog.text


# --- Streams (ADR 0030) ----------------------------------------------------------------


def lines(api: TestClient, path: str, body: dict[str, Any]) -> list[dict[str, Any]]:
    response = api.post(path, json=body)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    return [json.loads(line) for line in response.text.splitlines()]


ASK = {"source": "test", "question": "names?"}


@pytest.mark.db
def test_a_stream_reports_each_stage_then_the_same_answer(config_path: Path) -> None:
    replies = ('["items"]', "SELECT nope FROM items", "SELECT id, name FROM items ORDER BY id")
    got = lines(client(config_path, *replies), "/v1/ask/stream", ASK)
    steps, last = got[:-1], got[-1]
    assert [(s["stage"], s["decision"], s["next"]) for s in steps] == [
        ("request", "recorded", "link"),
        ("model", "ok", "link"),
        ("link", "linked", "generate"),
        ("model", "ok", "check"),
        ("allowlist", "accepted", "run"),
        ("execute", "failed", None),  # a repair or the end: only the agent knows
        ("model", "ok", "check"),
        ("allowlist", "accepted", "run"),
        ("execute", "succeeded", "answer"),
    ]
    assert "nope" in steps[5]["detail"]
    assert steps[8]["row_count"] == 3
    assert last["type"] == "answer"
    plain = client(config_path, *replies).post("/v1/ask", json=ASK).json()
    for field in ("request_id", "retry_token"):  # new for every request
        assert last["answer"].pop(field) != plain.pop(field)
    assert last["answer"] == plain


@pytest.mark.db
def test_steps_never_hold_row_values(config_path: Path) -> None:
    got = lines(client(config_path, '["items"]', "SELECT name FROM items"), "/v1/ask/stream", ASK)
    assert "plum" in json.dumps(got[-1])
    assert "plum" not in json.dumps(got[:-1])


@pytest.mark.db
def test_a_retry_can_be_streamed(config_path: Path) -> None:
    api = client(config_path, '["items"]', "SELECT count(*) FROM items")
    first = lines(api, "/v1/ask/stream", ASK)[-1]["answer"]
    again = lines(api, "/v1/retry/stream", {"token": first["retry_token"]})
    assert ("route", "started") in [(s["stage"], s["decision"]) for s in again[:-1]]
    assert again[-1]["answer"]["model"] == "second"
    assert again[-1]["answer"]["retry_of"] == first["request_id"]


@pytest.mark.db
@pytest.mark.parametrize(
    ("path", "body", "status"),
    [
        ("/v1/ask/stream", {"source": "nope", "question": "q"}, 404),
        ("/v1/ask/stream", {"source": "broken", "question": "q"}, 409),
        ("/v1/ask/stream", {"source": "test", "question": "q", "model": "x"}, 422),
        ("/v1/retry/stream", {"token": "garbage"}, 400),
        ("/v1/retry/stream", {"token": "garbage", "source": "test"}, 422),
    ],
)
def test_a_stream_refuses_the_same_requests(
    config_path: Path, path: str, body: dict[str, Any], status: int
) -> None:
    assert client(config_path).post(path, json=body).status_code == status


@pytest.mark.db
def test_a_failure_after_the_stream_began_is_its_last_line(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(config: ModelConfig) -> Provider:
        return FakeProvider([ProviderError("model error")], model_id=config.id)

    api = TestClient(create_app(load_config(config_path), failing, signer=SIGNER))
    got = lines(api, "/v1/ask/stream", ASK)
    assert got[0]["stage"] == "request"
    assert (got[-1]["type"], got[-1]["status"]) == ("error", 502)

    # No audit log: no step is reported, because nothing was recorded.
    monkeypatch.setenv(AUDIT_ENV, "postgresql://nobody@127.0.0.1:1/none")
    got = lines(api, "/v1/ask/stream", ASK)
    assert [(g["type"], g["status"]) for g in got] == [("error", 503)]


@pytest.mark.db
def test_an_unexpected_error_ends_the_stream_without_its_text(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("internal detail")

    api = client(config_path)
    monkeypatch.setattr("sqlwarden.service.answer", broken)
    assert lines(api, "/v1/ask/stream", ASK) == [
        {"type": "error", "status": 500, "detail": "Internal Server Error"}
    ]


def test_cells_become_json() -> None:
    from datetime import date
    from decimal import Decimal

    from sqlwarden.api import cell

    assert cell(Decimal("1.10")) == "1.10"  # exact, as text
    assert cell(date(2026, 12, 15)) == "2026-12-15"
    assert cell(b"\x01\xff") == "\\x01ff"
    assert cell(None) is None
    assert cell(3) == 3
    assert cell(1.5) == 1.5
    # Not null, which would read as a missing value; the text is PostgreSQL's.
    assert [cell(float(v)) for v in ("nan", "inf", "-inf")] == ["NaN", "Infinity", "-Infinity"]


@pytest.mark.db
def test_the_answer_lists_the_knowledge_entries_used(config_path: Path) -> None:
    (config_path.parent / "semantic" / "test.knowledge.md").write_text(
        "## Fruit name\nThe name column holds a fruit.\n\n## Unrelated\nNothing in common.\n"
    )
    asked = {"source": "test", "question": "Which fruit names are there?"}
    on = client(config_path, '["items"]', "SELECT name FROM items").post("/v1/ask", json=asked)
    assert on.json()["knowledge"] == ["Fruit name"]  # on by default (ADR 0040)
    assert on.json()["notes"] == []  # no embedding model configured: keyword search, quietly
    with config_path.open("a") as f:
        f.write("agent:\n  knowledge: false\n")
    off = client(config_path, '["items"]', "SELECT name FROM items").post("/v1/ask", json=asked)
    assert off.json()["knowledge"] == []


def add_reviewer(path: Path) -> None:
    """A local reviewer model, switched on (ADR 0033)."""
    data = yaml.safe_load(path.read_text())
    data["models"].append({"id": "reviewer", "provider": "ollama", "model": "r",
                           "data_use": "local"})  # fmt: skip
    data["review"] = {"model": "reviewer"}
    data.setdefault("agent", {})["review"] = True
    path.write_text(yaml.safe_dump(data))


def scripted(replies: dict[str, list[str]]) -> Callable[[ModelConfig], Provider]:
    return lambda config: FakeProvider(list(replies.get(config.id, [])), model_id=config.id)


@pytest.mark.db
def test_the_answer_says_what_the_reviewer_found(config_path: Path) -> None:
    add_reviewer(config_path)
    replies = {
        "local": ['["items"]', "SELECT name FROM items", "SELECT name FROM items WHERE id = 1"],
        "reviewer": ['{"verdict": "reject", "reason": "Every row, not the first."}',
                     '{"verdict": "accept", "reason": "One name."}'],
    }  # fmt: skip
    app = create_app(load_config(config_path), provider_factory=scripted(replies), signer=SIGNER)
    body = TestClient(app).post("/v1/ask", json={"source": "test", "question": "first?"}).json()
    assert body["rows"] == [["apple"]]
    assert body["model"] == "local"  # the writer, not the reviewer
    assert body["review"] == {
        "status": "accepted", "detail": "One name.", "rows_shown": True,
        "verdicts": ["reject", "accept"],
    }  # fmt: skip
    assert body["attempts"] == [{"sql": body["attempts"][0]["sql"], "problem": None}]
    assert "the reviewer rejected the first answer; this is the second" in body["notes"]


@pytest.mark.db
def test_the_first_answer_is_returned_when_the_rewrite_fails(config_path: Path) -> None:
    add_reviewer(config_path)
    replies = {
        "local": ['["items"]', "SELECT name FROM items", "SELECT nope FROM items"],
        "reviewer": ['{"verdict": "reject", "reason": "Wrong."}'],
    }
    app = create_app(load_config(config_path), provider_factory=scripted(replies), signer=SIGNER)
    body = TestClient(app).post("/v1/ask", json={"source": "test", "question": "q"}).json()
    assert body["outcome"] == "rows" and len(body["rows"]) == 3
    assert body["review"]["status"] == "rejected"
    assert [a["problem"] is not None for a in body["attempts"]] == [True]  # the failed rewrite
    assert any(n.startswith("the reviewer doubts this answer: Wrong.") for n in body["notes"])


@pytest.mark.db
def test_without_the_reviewer_the_review_is_null(config_path: Path) -> None:
    api = client(config_path, '["items"]', "SELECT name FROM items")
    assert api.post("/v1/ask", json={"source": "test", "question": "q"}).json()["review"] is None


def add_reviewer_off(path: Path) -> None:
    """A reviewer model is configured, but not switched on by default."""
    add_reviewer(path)
    data = yaml.safe_load(path.read_text())
    data["agent"]["review"] = False
    path.write_text(yaml.safe_dump(data))


REVIEWED = {
    "local": ['["items"]', "SELECT name FROM items"],
    "reviewer": ['{"verdict": "accept", "reason": "Every name."}'],
}


def reviewed_app(path: Path, replies: dict[str, list[str]]) -> tuple[TestClient, list[str]]:
    """The API, and the ids of the models it asked, in order."""
    asked: list[str] = []

    def factory(config: ModelConfig) -> Provider:
        provider = FakeProvider(list(replies.get(config.id, [])), model_id=config.id)
        complete = provider.complete

        def record(prompt: str) -> Completion:
            asked.append(config.id)
            return complete(prompt)

        provider.complete = record  # type: ignore[method-assign]
        return provider

    return TestClient(create_app(load_config(path), provider_factory=factory, signer=SIGNER)), asked


@pytest.mark.db
def test_a_request_can_switch_the_reviewer_on(config_path: Path) -> None:
    # F33: the person asking chooses; the configured default is off here.
    add_reviewer_off(config_path)
    api, asked = reviewed_app(config_path, REVIEWED)
    body = api.post("/v1/ask", json={"source": "test", "question": "q", "review": True}).json()
    assert body["review"]["status"] == "accepted"
    assert asked[-1] == "reviewer"


@pytest.mark.db
def test_the_configured_default_applies_when_the_request_does_not_choose(
    config_path: Path,
) -> None:
    add_reviewer_off(config_path)
    api, asked = reviewed_app(config_path, REVIEWED)
    assert api.post("/v1/ask", json={"source": "test", "question": "q"}).json()["review"] is None
    assert "reviewer" not in asked


@pytest.mark.db
def test_a_request_can_switch_the_reviewer_off(config_path: Path) -> None:
    add_reviewer(config_path)  # on by default
    api, asked = reviewed_app(config_path, REVIEWED)
    body = api.post("/v1/ask", json={"source": "test", "question": "q", "review": False}).json()
    assert body["review"] is None
    assert "reviewer" not in asked


@pytest.mark.db
def test_asking_for_a_reviewer_that_is_not_configured_is_refused(config_path: Path) -> None:
    api = client(config_path, '["items"]', "SELECT name FROM items")
    response = api.post("/v1/ask", json={"source": "test", "question": "q", "review": True})
    assert response.status_code == 400
    assert "no reviewer is configured" in response.json()["detail"]


@pytest.mark.db
@pytest.mark.parametrize("value", ["yes", 1, "x", None])
def test_the_review_choice_is_true_false_or_absent(config_path: Path, value: object) -> None:
    add_reviewer_off(config_path)
    api, _ = reviewed_app(config_path, REVIEWED)
    response = api.post("/v1/ask", json={"source": "test", "question": "q", "review": value})
    assert response.status_code == (200 if value is None else 422)


@pytest.mark.db
def test_turning_the_reviewer_on_does_not_pass_the_data_policy(config_path: Path) -> None:
    # S21: a private source never reaches a may_train reviewer, whoever asks for it.
    add_reviewer_off(config_path)
    data = yaml.safe_load(config_path.read_text())
    next(m for m in data["models"] if m["id"] == "reviewer")["data_use"] = "may_train"
    for source in data["data_sources"]:
        source["data_policy"] = "private"
    config_path.write_text(yaml.safe_dump(data))
    api, asked = reviewed_app(config_path, REVIEWED)
    body = api.post("/v1/ask", json={"source": "test", "question": "q", "review": True}).json()
    assert body["review"]["status"] == "not_reviewed"
    assert "data policy" in body["review"]["detail"]
    assert "reviewer" not in asked


@pytest.mark.db
def test_a_retry_keeps_the_review_choice_it_is_given(config_path: Path) -> None:
    add_reviewer_off(config_path)
    replies = {**REVIEWED, "second": REVIEWED["local"], "reviewer": REVIEWED["reviewer"] * 2}
    api, asked = reviewed_app(config_path, replies)
    first = api.post("/v1/ask", json={"source": "test", "question": "q", "review": True}).json()
    again = api.post("/v1/retry", json={"token": first["retry_token"], "review": True}).json()
    assert again["review"]["status"] == "accepted"
    assert asked.count("reviewer") == 2


@pytest.mark.db
def test_sources_say_whether_a_reviewer_can_be_chosen(config_path: Path) -> None:
    before = {s["name"]: s for s in client(config_path).get("/v1/sources").json()}
    assert before["test"]["reviewer"] is False
    add_reviewer_off(config_path)
    after = {s["name"]: s for s in client(config_path).get("/v1/sources").json()}
    assert after["test"]["reviewer"] is True
    assert after["test"]["review_by_default"] is False
