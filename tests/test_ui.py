"""The demonstration page (F14, plan M8): only the public API, and untrusted text as text.

The contract tests run the real page against the real API over HTTP, with fake models
and the test database, so a change to a response field breaks them. The others feed the
page fixed API replies that would be hard to get from a database.
"""

import ast
import json
import socket
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pyarrow as pa  # type: ignore[import-untyped]
import pytest
import uvicorn
from streamlit import config as streamlit_config
from streamlit.testing.v1 import AppTest

from sqlwarden.api import create_app
from sqlwarden.config import ModelConfig, load_config
from sqlwarden.providers.base import Completion, Provider
from sqlwarden.providers.fake import FakeProvider
from tests.test_api import AUDIT_ENV, SIGNER, add_reviewer_off, config_path, fake, scripted

__all__ = ["config_path"]  # a fixture, used by name

UI = Path(__file__).resolve().parent.parent / "ui"
APP = UI / "app.py"
EVIL = "![x](http://attacker.invalid/leak) <img src=http://attacker.invalid/y> **bold**"


@pytest.fixture(autouse=True)
def loopback() -> Iterator[None]:
    """AppTest starts no server, so it does not read ui/.streamlit/config.toml."""
    before = streamlit_config.get_option("server.address")
    streamlit_config.set_option("server.address", "127.0.0.1")
    yield
    streamlit_config.set_option("server.address", before)


def page() -> AppTest:
    return AppTest.from_file(APP, default_timeout=30).run()


def ask(at: AppTest, question: str = "names?") -> AppTest:
    at.text_area(key="question").set_value(question)
    return at.button(key="ask").click().run()


def texts(at: AppTest) -> str:
    return "\n".join(t.value for t in at.text)


def rendered_as_markdown(at: AppTest) -> str:
    """Everything the page gave to an element that interprets Markdown."""
    kinds = ("markdown", "caption", "error", "warning", "info", "success",
             "title", "header", "subheader")  # fmt: skip
    values = [getattr(e, "value", "") for kind in kinds for e in at.get(kind)]
    for kind in ("button", "expander", "selectbox", "status", "tab"):
        values += [getattr(e, "label", "") for e in at.get(kind)]
    return "\n".join(str(v) for v in values)


# --- Against the real API --------------------------------------------------------------


@pytest.fixture
def serve(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., str]]:
    servers: list[tuple[uvicorn.Server, threading.Thread]] = []

    def start(*replies: str, factory: Callable[[ModelConfig], Provider] | None = None) -> str:
        app = create_app(load_config(config_path), factory or fake(*replies), signer=SIGNER)
        sock = socket.create_server(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        servers.append((server, thread))
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline, "the API did not start"
            time.sleep(0.01)
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        monkeypatch.setenv("SQLWARDEN_API_URL", url)
        return url

    yield start
    for server, thread in servers:
        server.should_exit = True
        thread.join(10)


@pytest.mark.db
def test_a_question_shows_the_rows_and_the_sql(serve: Callable[..., str]) -> None:
    serve('["items"]', "SELECT id, name FROM items ORDER BY id")
    at = ask(page())
    assert not at.exception
    assert at.dataframe[0].value.values.tolist() == [[1, "apple"], [2, "pear"], [3, "plum"]]
    assert "sqlwarden_test" in at.code[0].value
    assert at.subheader[0].value == "SQL that ran"
    assert "names?" in texts(at)
    assert "Answered by: local" in texts(at)


@pytest.mark.db
def test_a_rejection_shows_its_reason_and_no_rows(serve: Callable[..., str]) -> None:
    serve('["items"]', "DELETE FROM items")
    at = ask(page(), "remove them")
    assert not at.exception
    assert "did not run" in at.error[0].value
    assert "Stopped at Check" in at.error[0].value
    assert "Delete statement; only queries are allowed" in texts(at)
    assert at.subheader[0].value == "SQL that was refused"
    assert at.code[0].value == "DELETE FROM items"
    assert len(at.dataframe) == 0


@pytest.mark.db
def test_a_repaired_answer_shows_the_failed_attempt(serve: Callable[..., str]) -> None:
    serve('["items"]', "SELECT nope FROM items", "SELECT count(*) FROM items")
    at = ask(page())
    assert not at.exception
    assert at.dataframe[0].value.values.tolist() == [[3]]
    assert any("nope" in c.value for c in at.code)
    assert "nope" in texts(at)  # the database's error


@pytest.mark.db
def test_retry_asks_the_next_model_the_same_question(serve: Callable[..., str]) -> None:
    serve('["items"]', "SELECT count(*) FROM items")
    at = ask(page(), "how many?")
    at.button(key="retry").click().run()
    assert not at.exception
    assert "Answered by: second" in texts(at)
    assert "Retry of:" in texts(at)
    assert "how many?" in texts(at)


@pytest.mark.db
def test_a_refused_source_is_explained_and_cannot_be_chosen(serve: Callable[..., str]) -> None:
    serve()
    at = page()
    assert at.selectbox[0].options == ["test"]
    assert "broken" in texts(at)
    assert "write_privileges" in texts(at)


@pytest.mark.db
def test_an_http_error_is_shown_and_clears_the_old_answer(
    serve: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    serve('["items"]', "SELECT count(*) FROM items")
    at = ask(page())
    assert len(at.dataframe) == 1
    monkeypatch.setenv(AUDIT_ENV, "postgresql://nobody@127.0.0.1:1/none")
    ask(at, "again?")
    assert not at.exception
    assert "unavailable" in at.error[0].value
    assert "audit" in texts(at)
    assert len(at.dataframe) == 0
    at.button(key="back").click().run()
    assert len(at.dataframe) == 1


@pytest.mark.db
def test_steps_arrive_while_the_model_is_still_working(serve: Callable[..., str]) -> None:
    release = threading.Event()

    class Waiting(FakeProvider):
        def complete(self, prompt: str) -> Completion:
            assert release.wait(10), "the first step never reached the client"
            return super().complete(prompt)

    url = serve(
        factory=lambda m: Waiting(['["items"]', "SELECT count(*) FROM items"], model_id=m.id)
    )
    body = {"source": "test", "question": "q"}
    with httpx.stream("POST", f"{url}/v1/ask/stream", json=body, timeout=10) as response:
        lines = response.iter_lines()
        assert json.loads(next(lines))["stage"] == "request"  # the model has not answered yet
        release.set()
        assert json.loads(list(lines)[-1])["type"] == "answer"


# --- Fixed API replies -----------------------------------------------------------------


def answer(**changes: Any) -> dict[str, Any]:
    return {
        "request_id": "r1", "source": "s", "outcome": "rows", "model": "m", "sql": "SELECT 1",
        "columns": ["a"], "rows": [[1]], "row_count": 1, "truncated": False,
        "tables_read": ["t"], "rejection": None,
        "failure": None, "stop": None, "attempts": [], "route": [], "linking": None,
        "notes": [], "retry_of": None, "retry_token": "t",
    } | changes  # fmt: skip


def final(changes: dict[str, Any]) -> list[dict[str, Any]]:
    """The stream's last line; none at all if the test wants it cut off."""
    if changes.get("cut_off"):
        return []
    return [{"type": "answer", "answer": answer(**changes)}]


def step(stage: str, decision: str, upcoming: str | None, **changes: Any) -> dict[str, Any]:
    return {
        "type": "step", "stage": stage, "decision": decision, "next": upcoming, "attempt": None,
        "purpose": None, "model": None, "reason": None, "detail": None, "sql": None,
        "row_count": None, "duration_ms": None,
    } | changes  # fmt: skip


@pytest.fixture
def replies(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[tuple[str, Any]]]:
    """Fix the API's answer; returns the list the POSTs will be recorded in."""

    def install(*steps: dict[str, Any], **changes: Any) -> list[tuple[str, Any]]:
        sent: list[tuple[str, Any]] = []
        source = {"name": "s", "usable": True, "data_policy": "public", "tables": [EVIL],
                  "problems": [], "warnings": [EVIL]}  # fmt: skip
        refused = source | {"name": "r", "usable": False, "problems": [EVIL]}

        def request(method: str, url: str, **kwargs: Any) -> httpx.Response:
            return httpx.Response(200, json=[source, refused])

        @contextmanager
        def stream(method: str, url: str, **kwargs: Any) -> Iterator[httpx.Response]:
            sent.append((url.removeprefix("http://127.0.0.1:8000"), kwargs["json"]))
            lines = [*steps, *final(changes)]
            yield httpx.Response(200, text="".join(json.dumps(line) + "\n" for line in lines))

        monkeypatch.delenv("SQLWARDEN_API_URL", raising=False)
        monkeypatch.setattr(httpx, "request", request)
        monkeypatch.setattr(httpx, "stream", stream)
        return sent

    return install


UNTRUSTED: list[dict[str, Any]] = [
    {"columns": [EVIL], "rows": [[EVIL]], "sql": EVIL, "notes": [EVIL],
     "tables_read": [EVIL], "attempts": [{"sql": EVIL, "problem": EVIL}],
     "linking": {"tables": [EVIL], "fallback": None},
     "route": [{"model": EVIL, "action": EVIL, "reason": EVIL, "detail": EVIL}],
     "review": {"status": "rejected", "detail": EVIL, "rows_shown": True, "verdicts": []}},
    {"outcome": "rejected", "rejection": {"reason": EVIL, "detail": EVIL}, "sql": EVIL},
    {"outcome": "failed", "failure": {"kind": EVIL, "message": EVIL}, "sql": EVIL},
    {"outcome": "stopped", "stop": {"reason": EVIL, "detail": EVIL}, "sql": None},
]  # fmt: skip


@pytest.mark.parametrize("changes", UNTRUSTED, ids=["rows", "rejected", "failed", "stopped"])
def test_untrusted_text_never_reaches_markdown(
    replies: Callable[..., Any], changes: dict[str, Any]
) -> None:
    # Every stage and decision the API can report, plus one this page does not know.
    evil = {"purpose": EVIL, "model": EVIL, "reason": EVIL, "detail": EVIL, "sql": EVIL}
    known = [("request", "recorded"), ("model", "ok"), ("model", "error"), ("link", "linked"),
             ("link", "fallback"), ("allowlist", "accepted"), ("allowlist", "rejected"),
             ("cost", "rejected"), ("execute", "succeeded"), ("execute", "failed"),
             ("route", "left"), ("route", EVIL), ("knowledge", "found"),
             ("review", "reject"), ("review", "not_reviewed"), ("review", EVIL),
             (EVIL, EVIL)]  # fmt: skip
    replies(*(step(stage, decision, None, **evil) for stage, decision in known), **changes)
    at = ask(page(), EVIL)
    ask(at, EVIL)  # two answers, so the session list shows the question as well
    assert not at.exception
    assert "attacker" in texts(at)  # shown, as plain text
    assert "attacker" not in rendered_as_markdown(at)


def test_one_question_is_one_request_with_only_the_public_fields(
    replies: Callable[..., list[tuple[str, Any]]],
) -> None:
    sent = replies()
    at = ask(page(), "  how many?  ")
    at.run()  # a rerun of the page does not ask again
    assert sent == [("/v1/ask/stream", {"source": "s", "question": "how many?"})]
    # Disabling a control makes Streamlit drop its value; the page keeps the question.
    assert at.text_area(key="question").value == "  how many?  "
    at.text_input(key="hint").set_value("a hint")
    at.button(key="ask").click().run()
    assert sent[1][1] == {"source": "s", "question": "how many?", "evidence": "a hint"}
    at.button(key="retry").click().run()
    assert sent[2:] == [("/v1/retry/stream", {"token": "t"})]
    assert at.text_input(key="hint").value == "a hint"


def test_an_empty_question_is_not_sent(replies: Callable[..., list[tuple[str, Any]]]) -> None:
    sent = replies()
    ask(page(), "   ")
    assert sent == []


def phases(at: AppTest) -> list[str]:
    """The last phase bar on the page, as `state name`."""
    icons = {"check_circle": "done", "pending": "now", "cancel": "failed", "error:": "declined"}
    names = ("Log", "Pick tables", "Write SQL", "Check", "Run")
    bar = [m.value for m in at.markdown if m.value.endswith(tuple(f"] {n}" for n in names))]
    return [next((v for k, v in icons.items() if k in text), "waiting") for text in bar[-5:]]


def test_the_phases_show_only_what_was_reported(replies: Callable[..., Any]) -> None:
    start = [
        step("request", "recorded", "link"),
        step("model", "ok", "link", purpose="link"),
        step("link", "linked", "generate"),
        step("model", "ok", "check", purpose="generate"),
    ]
    replies(*start, step("allowlist", "rejected", None), outcome="rejected",
            rejection={"reason": "write", "detail": "d"})  # fmt: skip
    assert phases(ask(page())) == ["done", "done", "done", "failed", "waiting"]
    replies(*start, step("allowlist", "accepted", "run"), step("execute", "failed", None),
            step("model", "ok", "check", purpose="repair"), step("allowlist", "accepted", "run"),
            step("execute", "succeeded", "answer"))  # fmt: skip
    assert phases(ask(page())) == ["done"] * 5
    replies()  # an API that reports no steps: no phase is claimed
    assert phases(ask(page())) == ["waiting"] * 5


@pytest.mark.db
def test_a_model_that_declines_is_not_shown_as_success(serve: Callable[..., str]) -> None:
    serve('["items"]', "SELECT 'I will not delete the table' AS message")
    at = ask(page(), "delete the table")
    assert not at.exception
    assert len(at.success) == 0
    assert "did not query your data" in at.warning[0].value
    assert phases(at)[2] == "declined"
    assert not any(":green" in m.value for m in at.markdown if m.value.endswith(("Check", "Run")))


@pytest.mark.parametrize(
    ("changes", "where", "why"),
    [
        ({"outcome": "rejected", "rejection": {"reason": "write", "detail": "Delete"}},
         "Stopped at Check", "tried to change data"),
        ({"outcome": "failed", "failure": {"kind": "timeout", "message": "m"}},
         "Stopped at Run", "too long"),
        ({"outcome": "stopped", "stop": {"reason": "request_limit", "detail": "d"}, "sql": None},
         "Stopped at Write SQL", "no query"),
    ],
)  # fmt: skip
def test_a_failure_names_its_phase_and_reason(
    replies: Callable[..., Any], changes: dict[str, Any], where: str, why: str
) -> None:
    replies(**changes | {"tables_read": None})
    at = ask(page())
    assert not at.exception
    assert where in at.error[0].value
    assert why in at.error[0].value


def test_a_stream_cut_off_is_not_an_answer(replies: Callable[..., Any]) -> None:
    replies(step("request", "recorded", "link"), cut_off=True)
    at = ask(page())
    assert not at.exception
    assert "stopped before it finished" in at.error[0].value
    assert len(at.dataframe) == 0


def test_an_example_fills_the_question_and_sends_nothing(
    replies: Callable[..., list[tuple[str, Any]]],
) -> None:
    sent = replies()
    at = page().button(key="Try to delete data").click().run()
    assert at.text_area(key="question").value == "Delete every row from every table."
    assert sent == []


def test_an_earlier_answer_is_shown_again_without_a_request(
    replies: Callable[..., list[tuple[str, Any]]],
) -> None:
    sent = replies()
    at = ask(page(), "first")
    ask(at, "second")
    assert len(sent) == 2
    assert "second" in [t.value for t in at.text]
    at.selectbox(key="shown").set_value(0).run()
    assert not at.exception
    assert "first" in [t.value for t in at.text]
    assert "second" not in [t.value for t in at.text]
    assert len(sent) == 2


def test_repeated_column_names_and_large_integers_survive(replies: Callable[..., Any]) -> None:
    big = 2**62 + 1
    replies(columns=["a", "a", "a"], rows=[[big, "1.10", None], [None, "2.20", None]], row_count=2)
    at = ask(page())
    assert not at.exception
    frame = at.dataframe[0].value
    assert list(frame.columns) == ["a", "a (2)", "a (3)"]
    # What the browser receives; `.value` goes through floating point on the way back.
    data = at.dataframe[0].proto.arrow_data.data
    assert pa.ipc.open_stream(data).read_all().column(0).to_pylist() == [big, None]
    assert frame["a (2)"].tolist() == ["1.10", "2.20"]


def test_the_api_being_down_is_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SQLWARDEN_API_URL", "http://127.0.0.1:1")
    at = page()
    assert not at.exception
    assert "sqlwarden serve" in at.error[0].value


def test_a_page_open_to_the_network_says_so(replies: Callable[..., Any]) -> None:
    replies()
    assert len(page().warning) == 0
    streamlit_config.set_option("server.address", "0.0.0.0")  # noqa: S104 (the case tested)
    assert "no login" in page().warning[0].value


# --- The page's own code and settings --------------------------------------------------


def test_the_page_imports_nothing_from_sqlwarden() -> None:
    # Plan M8: it uses only the public API. No sqlwarden code, no database driver.
    found = set()
    for node in ast.walk(ast.parse(APP.read_text())):
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            found.add((node.module or "").split(".")[0])
    assert found - sys.stdlib_module_names == {"httpx", "pandas", "streamlit"}


def test_the_shipped_settings_keep_the_page_local_and_quiet() -> None:
    settings = tomllib.loads((UI / ".streamlit" / "config.toml").read_text())
    assert settings["server"]["address"] == "127.0.0.1"
    assert settings["browser"]["gatherUsageStats"] is False
    assert settings["client"]["showErrorDetails"] == "none"


def test_a_review_has_its_own_phase_only_when_it_happens(replies: Callable[..., Any]) -> None:
    ran = [
        step("request", "recorded", "generate"),
        step("model", "ok", "check", purpose="generate"),
        step("allowlist", "accepted", "run"),
    ]
    replies(*ran, step("execute", "succeeded", "answer"))
    assert not any(m.value.endswith("] Review") for m in ask(page()).markdown)
    replies(*ran, step("execute", "succeeded", "review"),
            step("model", "ok", "review", purpose="review"),
            step("review", "accept", "answer"),
            review={"status": "accepted", "detail": "Fine.", "rows_shown": True,
                    "verdicts": ["accept"]})  # fmt: skip
    at = ask(page())
    bar = [m.value for m in at.markdown if m.value.endswith("] Review")]
    assert bar and "check_circle" in bar[-1]
    assert phases(at) == ["done", "waiting", "done", "done", "done"]  # the review did not reset
    assert "The reviewer found no mistake" in rendered_as_markdown(at)


def test_a_rejected_answer_is_shown_with_the_reviewers_reason(
    replies: Callable[..., Any],
) -> None:
    replies(review={"status": "rejected", "detail": "Counts every order.", "rows_shown": True,
                    "verdicts": ["reject", "reject"]})  # fmt: skip
    at = ask(page())
    assert any("doubts this answer" in w.value for w in at.warning)
    assert "Counts every order." in texts(at)


# --- Choosing the reviewer per question (F33) --------------------------------------------

ACCEPTS = '{"verdict": "accept", "reason": "Every name."}'


@pytest.mark.db
def test_without_a_reviewer_there_is_nothing_to_choose(serve: Callable[..., str]) -> None:
    serve()
    assert not page().checkbox


@pytest.mark.db
def test_the_reviewer_is_chosen_for_one_question(
    serve: Callable[..., str], config_path: Path
) -> None:
    add_reviewer_off(config_path)
    serve(factory=scripted({"local": ['["items"]', "SELECT name FROM items"] * 2,
                            "reviewer": [ACCEPTS]}))  # fmt: skip
    at = page()
    assert at.checkbox(key="review").value is False  # the configured default: off
    at.checkbox(key="review").check().run()
    ask(at)
    assert not at.exception
    assert "A reviewer model found no mistake" in rendered_as_markdown(at)
    at.checkbox(key="review").uncheck().run()
    ask(at, "again?")
    assert "A reviewer model found no mistake" not in rendered_as_markdown(at)


@pytest.mark.db
def test_a_retry_keeps_the_reviewer_choice(serve: Callable[..., str], config_path: Path) -> None:
    add_reviewer_off(config_path)
    serve(factory=scripted({"local": ['["items"]', "SELECT name FROM items"],
                            "second": ['["items"]', "SELECT name FROM items"],
                            "reviewer": [ACCEPTS, ACCEPTS]}))  # fmt: skip
    at = page()
    at.checkbox(key="review").check().run()
    ask(at)
    at.button(key="retry").click().run()
    assert not at.exception
    assert "Answered by: second" in texts(at)
    assert "A reviewer model found no mistake" in rendered_as_markdown(at)
