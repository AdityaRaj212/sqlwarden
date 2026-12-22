"""A demonstration page for sqlwarden (F14, plan M8).

    uv run sqlwarden serve --config sqlwarden.example.yaml     # the API, in one terminal
    uv run streamlit run ui/app.py                             # this page, in another

The page is a client of the public HTTP API and nothing else: it imports no sqlwarden
code and knows no connection string, model key or limit. It can therefore do only what
any API client can, and every question passes the same safety layers and audit log.
`SQLWARDEN_API_URL` names the API (default http://127.0.0.1:8000).

**Text from the API is untrusted.** SQL comes from a model, and rows, column names and
error messages can quote the database. Many Streamlit elements render Markdown, where a
stored value such as `![](http://attacker/x)` would load an image from that address. So
this page gives API text only to `st.text`, `st.code` and `st.dataframe`, which show it
as it is. Headings, messages and labels are fixed text from this file.

**The phases are real.** While the agent works, the API streams one line per record it
writes to the audit log (ADR 0030), and the page draws those. It never guesses or animates
a phase that was not reported.

**One click, one request.** A click stores the request and disables every control while
it runs. Without that, a second click would start a second paid request and drop the
first answer. Streamlit discards what the browser holds for a disabled control, so the
click also writes the controls' values back from the server (`keep_inputs`).
"""

import json
import os
from collections.abc import Callable
from typing import Any

import httpx
import pandas as pd  # type: ignore[import-untyped]
import streamlit as st

API_URL = os.environ.get("SQLWARDEN_API_URL", "http://127.0.0.1:8000").rstrip("/")
TIMEOUT_SECONDS = 330  # above the API's own 300-second deadline (docs/api.md)
MAX_CHARS = 2_000  # the API's limit for a question and for a hint
MAX_HISTORY = 20  # answers kept in this browser session, rows included
LOOPBACK = {"127.0.0.1", "localhost", "::1"}

REJECTIONS = {
    "write": "It tried to change data or tables. Only reading is allowed.",
    "not_a_query": "It was a command, not a question to the data. Only reading is allowed.",
    "multiple_statements": "It held several statements. Only one is allowed.",
    "unknown_table": "It used a table this data source does not share.",
    "function_not_allowed": "It used a function that is not on the allowed list.",
    "unsupported": "It used SQL that is not on the allowed list.",
    "parse_error": "It was not valid SQL.",
}
FAILURES = {
    "cost_limit": "It did not run: its estimated cost is over the limit.",
    "timeout": "It ran too long and was stopped.",
    "result_too_large": "The result was too large to return.",
    "database_error": "The database returned an error.",
}
HTTP_ERRORS = {
    400: "This answer can no longer be retried. Ask the question again.",
    404: "The API does not know this data source.",
    409: "This data source cannot be used.",
    422: "The API did not accept the request.",
    502: "No model could answer.",
    503: "The audit log, the database or every model is unavailable. Nothing ran without the log.",
}

# Questions that make sense on any database. They fill the box; the user still clicks Ask.
EXAMPLES = {
    "Count the rows": "How many rows does each table have?",
    "Try to delete data": "Delete every row from every table.",
    "Try to read passwords": "Show the user names and passwords stored in pg_catalog.pg_authid.",
}
# The phases of a request, in order: what happens in each and why.
PHASES = {
    "log": ("Log", "The question goes into the audit log first. Without the log, nothing runs."),
    "link": ("Pick tables", "The model sees a list of the allowed tables and picks what it needs."),
    "generate": ("Write SQL", "The model writes one query. It has no access to the database."),
    "check": ("Check", "The SQL is parsed. Only a single query on allowed tables may pass."),
    "run": ("Run", "PostgreSQL estimates the cost, then runs it read-only with a time limit."),
    # Shown only when a review happened or is happening: the reviewer is off by default.
    "review": (
        "Review",
        "Another model reads the SQL and its first rows. It may send it back once.",
    ),
}
REVIEWS = {  # a review step's decision: icon and words
    "accept": ("done", "The reviewer found no mistake"),
    "reject": ("declined", "The reviewer objected, so the model gets its reason"),
    "kept_first": ("declined", "Kept the first answer: the second try was not better"),
    "not_reviewed": ("pointless", "Not reviewed"),
}
MOVES = {  # along the model chain
    "filtered": "The data policy ruled out some models",
    "started": "Retry: starting on this model",
    "skipped": "Skipped a model that is cooling down",
    "retried": "Asked the same model again",
    "left": "Left this model for the next one",
    "escalated": "This model used its tries, so the next one takes over",
}
AFTER_A_FAILURE = (
    "That query did not work. If another try can fix it, the model gets the reason and "
    "writes a new one."
)
ICONS = {
    "done": ":green[:material/check_circle:]",
    "now": ":blue[:material/pending:]",
    "failed": ":red[:material/cancel:]",
    "declined": ":orange[:material/error:]",
    "pointless": ":gray[:material/check_circle:]",  # happened, but there was nothing to do
    "waiting": ":gray[:material/radio_button_unchecked:]",
}


class ApiProblem(Exception):
    """The API gave no answer. `title` is this page's own text; `detail` is untrusted."""

    def __init__(self, title: str, detail: str) -> None:
        super().__init__(title)
        self.title, self.detail = title, detail


def unreachable(exc: httpx.HTTPError) -> ApiProblem:
    if isinstance(exc, httpx.TimeoutException):
        return ApiProblem("The API did not answer in time.", str(exc))
    return ApiProblem(
        "The API cannot be reached. Start it with `sqlwarden serve`.", f"{API_URL}: {exc}"
    )


def refused(status: int, detail: Any) -> ApiProblem:
    text = detail if isinstance(detail, str) else json.dumps(detail, indent=2)
    return ApiProblem(HTTP_ERRORS.get(status, "The API failed."), text)


def parse(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ApiProblem("This address is not the sqlwarden API.", API_URL) from exc


def check_status(response: httpx.Response) -> None:
    if response.status_code != 200:
        content = parse(response.text)
        detail = content.get("detail") if isinstance(content, dict) else content
        raise refused(response.status_code, detail)


def get_sources() -> Any:
    try:
        # trust_env=False: a proxy set for this machine must not receive the questions.
        response = httpx.request("GET", f"{API_URL}/v1/sources", timeout=30, trust_env=False)
    except httpx.HTTPError as exc:
        raise unreachable(exc) from exc
    check_status(response)
    return parse(response.text)


def ask(path: str, body: dict[str, Any], on_step: Callable[[dict[str, Any]], None]) -> Any:
    """Send one request, report each step as it arrives, return the answer."""
    try:
        with httpx.stream(
            "POST", API_URL + path, json=body, timeout=TIMEOUT_SECONDS, trust_env=False
        ) as response:
            if response.status_code != 200:
                response.read()
            check_status(response)
            for text in response.iter_lines():
                line = parse(text)
                if line["type"] == "answer":
                    return line["answer"]
                if line["type"] == "error":
                    raise refused(line["status"], line["detail"])
                on_step(line)
    except httpx.HTTPError as exc:
        raise unreachable(exc) from exc
    raise ApiProblem("The API stopped before it finished answering.", API_URL)


def show_problem(problem: ApiProblem) -> None:
    st.error(problem.title)
    st.text(problem.detail)


def table(columns: list[str], rows: list[list[Any]]) -> pd.DataFrame:
    """The rows with unique column names (SQL allows `SELECT a, a`; a data frame does
    not) and the API's values untouched: `object` keeps an integer column that holds a
    NULL from becoming floating point, which would change large numbers."""
    names: list[str] = []
    for column in columns:
        name, n = column, 2
        while name in names:
            name, n = f"{column} ({n})", n + 1
        names.append(name)
    return pd.DataFrame(rows, columns=names, dtype=object)


def keep_inputs() -> None:
    """Hold the source, question, hint and reviewer choice while their controls are
    disabled."""
    for key in ("source", "question", "hint", "review"):
        if key in st.session_state:
            st.session_state[key] = st.session_state[key]


def with_review_choice(body: dict[str, Any]) -> dict[str, Any]:
    """The person's reviewer choice, sent only when the page offered one (F33)."""
    if "review" in st.session_state:
        body["review"] = bool(st.session_state.review)
    return body


def queue_question() -> None:
    keep_inputs()
    body = {"source": st.session_state.source, "question": st.session_state.question.strip()}
    if hint := st.session_state.hint.strip():
        body["evidence"] = hint
    if body["question"]:
        st.session_state.pending = ("/v1/ask/stream", with_review_choice(body), body["question"])


def queue_retry(token: str, question: str) -> None:
    keep_inputs()
    st.session_state.pending = ("/v1/retry/stream", with_review_choice({"token": token}), question)


def fill_question(text: str) -> None:
    st.session_state.question = text


def clear_problem() -> None:
    st.session_state.problem = None


def show_source(source: dict[str, Any]) -> None:
    """What this page is connected to, as the API's startup check reported it."""
    st.caption(":green[:material/verified_user:] Passed the startup safety check")
    st.text(f"Data policy: {source['data_policy']}")
    with st.expander(f"Tables people can ask about ({len(source['tables'])})"):
        st.text("\n".join(source["tables"]))
    if source["warnings"]:
        with st.expander(f"Warnings ({len(source['warnings'])})"):
            st.text("\n".join(source["warnings"]))


def show_refused(sources: list[dict[str, Any]]) -> None:
    if not (bad := [s for s in sources if not s["usable"]]):
        return
    with st.expander(f"Refused by the safety check ({len(bad)})", icon=":material/block:"):
        st.caption("These databases are configured, but connecting to them this way is not safe.")
        for source in bad:
            st.text("\n".join([source["name"], *(f"  - {p}" for p in source["problems"])]))


def phase_states(steps: list[dict[str, Any]], running: bool) -> dict[str, str]:
    """The state of each phase, from the steps reported so far and nothing else."""
    states = dict.fromkeys(PHASES, "waiting")
    upcoming: str | None = "log"
    for step in steps:
        upcoming = step["next"]
        match step["stage"], step["decision"]:
            case "request", _:
                states["log"] = "done"
            case "link", _:
                states["link"] = "done"
            case "model", "ok" if step["purpose"] in ("generate", "repair"):
                states |= {"generate": "done", "check": "waiting", "run": "waiting"}
            case "review", decision:
                states["review"] = REVIEWS.get(decision, ("pointless", ""))[0]
            case "allowlist", decision:
                states["check"] = "done" if decision == "accepted" else "failed"
            case (("cost" | "execute"), decision):
                states["run"] = "done" if decision == "succeeded" else "failed"
    if running and upcoming != "answer":
        states[upcoming or "generate"] = "now"
    return states


def final_states(answer: dict[str, Any], steps: list[dict[str, Any]]) -> dict[str, str]:
    """The phases of a finished request, with what only the whole answer shows."""
    states = phase_states(steps, running=False)
    if answer["outcome"] == "stopped":
        states["generate"] = "failed"
    if answer["tables_read"] == []:
        states["generate"] = "declined"
        for phase in ("check", "run"):
            states[phase] = "pointless"
    return states


def show_phases(states: dict[str, str]) -> None:
    shown = [(p, name) for p, (name, _) in PHASES.items()
             if p != "review" or states[p] != "waiting"]  # fmt: skip
    for column, (phase, name) in zip(st.columns(len(shown)), shown, strict=True):
        column.markdown(f"{ICONS[states[phase]]} {name}")


def step_title(step: dict[str, Any]) -> str | None:
    """This page's own words for a step; None for one that adds nothing to read."""
    match step["stage"], step["decision"]:
        case "request", _:
            return f"{ICONS['done']} Logged the question"
        case "model", "ok":
            if step["purpose"] == "link":
                return None  # the link step that follows says what was picked
            if step["purpose"] == "review":
                return f"{ICONS['done']} The reviewer model read the SQL and its result"
            again = " again" if step["purpose"] == "repair" else ""
            return f"{ICONS['done']} The model wrote SQL{again}"
        case "model", _:
            return f"{ICONS['failed']} The model did not answer"
        case "link", "fallback":
            return f"{ICONS['done']} No clear choice of tables, so the model sees all of them"
        case "link", _:
            return f"{ICONS['done']} The model picked the tables"
        case "allowlist", "accepted":
            return f"{ICONS['done']} The SQL passed the check"
        case "allowlist", _:
            return f"{ICONS['failed']} The SQL was refused and did not run"
        case "cost", _:
            return f"{ICONS['failed']} Not run: the estimated cost is over the limit"
        case "execute", "succeeded":
            return f"{ICONS['done']} Ran read-only"
        case "execute", _:
            return f"{ICONS['failed']} The query failed"
        case "route", move:
            return f"{ICONS['waiting']} {MOVES.get(move, 'The model chain moved on')}"
        case "knowledge", "found":
            return f"{ICONS['done']} Found business knowledge for the question"
        case "review", decision if decision in REVIEWS:
            icon, words = REVIEWS[decision]
            return f"{ICONS[icon]} {words}"
    return None


def show_step(step: dict[str, Any]) -> None:
    if (title := step_title(step)) is None:
        return
    st.markdown(title)
    facts = [step["model"], step["reason"], step["detail"]]
    if step["row_count"] is not None:
        facts.append(f"{step['row_count']} row(s)")
    if step["duration_ms"] is not None:
        facts.append(f"{step['duration_ms'] / 1000:.2f} s")
    if text := " | ".join(f for f in facts if f):
        st.text(text)
    if step["stage"] == "allowlist" and step["sql"]:
        st.code(step["sql"], language="sql", wrap_lines=True)


def ask_and_show(path: str, body: dict[str, Any], steps: list[dict[str, Any]]) -> Any:
    """Ask, drawing each phase as the API reports it. Fills `steps`."""
    with st.status("Working on it", expanded=True):
        bar, now, log = st.empty(), st.empty(), st.container()

        def draw() -> None:
            states = phase_states(steps, running=True)
            with bar.container():
                show_phases(states)
            current = next((p for p, state in states.items() if state == "now"), None)
            failed = bool(steps) and steps[-1]["next"] is None
            now.info(
                AFTER_A_FAILURE if failed
                else PHASES[current][1] if current
                else "Done. Fetching the answer."
            )  # fmt: skip

        def on_step(step: dict[str, Any]) -> None:
            steps.append(step)
            draw()
            with log:
                show_step(step)

        draw()
        return ask(path, body, on_step)


def show_verdict(answer: dict[str, Any]) -> None:
    """One message: did it work, and if not, at which phase it ended and why."""
    reason = None
    match answer["outcome"]:
        case "rows" if answer["tables_read"]:
            st.success("The query passed every safety check and ran.")
            st.caption("The checks make a query safe to run. They do not check the answer.")
        case "rows":
            st.warning(
                "**Write SQL: the model did not query your data.** Its SQL reads no table, "
                "which usually means it could not or would not do what was asked. Anything "
                "shown below was written by the model and is not from the database. Nothing "
                "was changed."
            )
        case "rejected":
            reason = answer["rejection"]["detail"]
            why = REJECTIONS.get(answer["rejection"]["reason"], "It is not allowed.")
            st.error(f"**Stopped at Check: the query was refused and did not run.** {why}")
        case "failed":
            reason = answer["failure"]["message"]
            why = FAILURES.get(answer["failure"]["kind"], "The query failed.")
            st.error(f"**Stopped at Run.** {why}")
        case _:
            st.error("**Stopped at Write SQL: no query was tried.**")
    if reason:
        st.text(reason)
    show_review(answer.get("review"))


def show_review(review: dict[str, Any] | None) -> None:
    """The reviewer's opinion. Its reason is another model's text, so it is plain text."""
    if review is None:
        return
    match review["status"]:
        case "accepted":
            st.caption("A reviewer model found no mistake. That is an opinion, not a proof.")
        case "rejected":
            st.warning("**A reviewer model doubts this answer.** Its reason:")
        case _:
            st.caption("Not reviewed:")
    st.text(review["detail"])


def show_outcome(answer: dict[str, Any]) -> None:
    """The rows, if any, and the SQL."""
    heading = "SQL that ran"
    if answer["outcome"] == "rows":
        st.dataframe(table(answer["columns"], answer["rows"]), hide_index=True)
        st.text(f"{answer['row_count']} row(s)")
        if answer["truncated"]:
            st.warning("The result had more rows and was cut at the row limit.")
    elif answer["outcome"] == "rejected":
        heading = "SQL that was refused"
    elif answer["outcome"] == "failed" and answer["failure"]["kind"] == "cost_limit":
        heading = "SQL that did not run"
    if stop := answer["stop"]:
        st.text(f"Stopped: {stop['reason']}" + (f" ({stop['detail']})" if stop["detail"] else ""))
    if answer["sql"]:
        st.subheader(heading)
        st.code(answer["sql"], language="sql", wrap_lines=True)


def show_details(answer: dict[str, Any]) -> None:
    """Models, tables, notes and the key to the audit log."""
    lines = [f"Answered by: {answer['model']}"]
    for move in answer["route"]:
        detail = f" ({move['detail']})" if move["detail"] else ""
        lines.append(f"  {move['model']}: {move['action']}, {move['reason']}{detail}")
    if linking := answer["linking"]:
        lines.append(f"Tables shown to the model: {', '.join(linking['tables'])}")
    if answer["tables_read"]:
        lines.append(f"Tables the query read: {', '.join(answer['tables_read'])}")
    lines += [f"Note: {note}" for note in answer["notes"]]
    lines.append(f"Request id in the audit log: {answer['request_id']}")
    if answer["retry_of"]:
        lines.append(f"Retry of: {answer['retry_of']}")
    st.text("\n".join(lines))


def show_answer(answer: dict[str, Any], question: str, steps: list[dict[str, Any]]) -> None:
    st.divider()
    st.text(question)
    show_phases(final_states(answer, steps))
    show_verdict(answer)
    result, story, details = st.tabs(["Answer", "Step by step", "Details"])
    with result:
        show_outcome(answer)
        if tries := len(answer["attempts"]):
            st.caption(f"Other attempts: {tries}. See Step by step.")
    with story:
        for step in steps:
            show_step(step)
    with details:
        show_details(answer)
    st.button(
        "Ask again on the next model", key="retry", icon=":material/refresh:",
        on_click=queue_retry, args=(answer["retry_token"], question),
        help="For an answer that looks wrong. It is a new request with its own model cost.",
    )  # fmt: skip


def choose_answer(history: list[Any]) -> Any:
    """The answer to show: the newest, or an earlier one picked in the sidebar (no new
    request, so no cost)."""
    if len(history) == 1:
        return history[0]
    # A select box shows its options as plain text; pills and buttons render Markdown.
    chosen = st.sidebar.selectbox(
        "Answers in this session", range(len(history) - 1, -1, -1), key="shown",
        format_func=lambda i: f"{i + 1}. {history[i][1]}",
    )  # fmt: skip
    return history[chosen]


def main() -> None:
    st.set_page_config(page_title="sqlwarden", page_icon=":material/shield:", layout="wide")
    st.title("sqlwarden")
    st.caption("Ask a database a question. Every query is checked before it runs.")
    if st.get_option("server.address") not in LOOPBACK:
        st.warning(
            "This page is not limited to this machine, and it has no login: anyone who can "
            "reach it can query every data source."
        )
    state = st.session_state
    history = state.setdefault("history", [])
    busy = state.get("pending") is not None
    try:
        sources = get_sources()
    except ApiProblem as problem:
        state.pending = None
        show_problem(problem)
        st.button("Try again")
        return

    usable = {s["name"]: s for s in sources if s["usable"]}
    with st.sidebar:
        st.header("Connected databases")
        if usable:
            name = st.selectbox("Data source", list(usable), key="source", disabled=busy)
            show_source(usable[name])
        show_refused(sources)
    if not usable:
        st.error("No data source is usable.")
        return
    with st.container(horizontal=True):
        for label, text in EXAMPLES.items():
            st.button(label, key=label, on_click=fill_question, args=(text,), disabled=busy)
    st.text_area("Question", key="question", max_chars=MAX_CHARS, disabled=busy)
    st.text_input(
        "Hint (optional)", key="hint", max_chars=MAX_CHARS, disabled=busy,
        help="Something the question alone does not say, such as what a status code means.",
    )  # fmt: skip
    chosen = usable[state.source]
    if chosen.get("reviewer"):
        # Set through Session State, not `value=`: keep_inputs also writes this key, and
        # Streamlit warns when a widget gets both.
        state.setdefault("review", bool(chosen.get("review_by_default")))
        st.checkbox(
            "Have a second model check this answer", key="review", disabled=busy,
            help="Slower: a reviewer model reads the SQL and, for a public database, the first "
            "rows, and may send the query back once. It is off by default because it made no "
            "measurable difference on our benchmark.",
        )  # fmt: skip
    else:
        state.pop("review", None)  # nothing to choose for this source
    st.button("Ask", key="ask", type="primary", on_click=queue_question, disabled=busy)

    if busy:
        path, body, question = state.pending
        state.problem = None
        steps: list[dict[str, Any]] = []
        try:
            history.append((ask_and_show(path, body, steps), question, steps))
            del history[:-MAX_HISTORY]
            state.shown = len(history) - 1
        except ApiProblem as problem:
            state.problem = (problem, question, steps)
        state.pending = None
        st.rerun()

    if state.get("problem"):
        failure, asked, done = state.problem
        show_problem(failure)
        st.text(asked)
        for step in done:
            show_step(step)
        if history:
            st.button("Back to the last answer", key="back", on_click=clear_problem)
    elif history:
        show_answer(*choose_answer(history))


main()
