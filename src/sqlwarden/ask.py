"""One question, one attempt: schema, prompt, SQL, check, run (M1).

M4 replaces this with the agent loop (linking, repair); M5 adds the router and the data
policy. Until then only data sources marked `public` are accepted (docs/plan.md).
"""

from dataclasses import dataclass, replace

from sqlwarden.config import Config
from sqlwarden.executor import QueryFailure, QueryResult, connect, run_query
from sqlwarden.prompt import build_prompt, extract_sql
from sqlwarden.providers.base import Provider
from sqlwarden.safety.allowlist import Rejected, check_sql
from sqlwarden.schema_info import describe_tables


class SourceNotAllowed(Exception):
    """The data source may not be used yet."""


@dataclass(frozen=True)
class AskResult:
    data_source: str
    model_id: str
    sql_from_model: str
    sql_executed: str | None
    rejection: Rejected | None
    failure: QueryFailure | None
    result: QueryResult | None
    model_output_truncated: bool


def ask(
    config: Config,
    source_name: str,
    question: str,
    provider: Provider,
    evidence: str | None = None,
) -> AskResult:
    source = config.data_source(source_name)
    # Checked before anything connects or any prompt is built.
    if source.data_policy != "public":
        raise SourceNotAllowed(
            f"data source {source.name!r} is {source.data_policy}; until the data policy "
            "is enforced (milestone M5) only public data sources are accepted"
        )
    with connect(source.dsn()) as conn:
        schema = describe_tables(conn, source.db_schema, source.tables)
        completion = provider.complete(build_prompt(schema, question, evidence))
        sql = extract_sql(completion.text)
        verdict = check_sql(sql, source.db_schema, frozenset(source.tables))
        answer = AskResult(
            data_source=source.name,
            model_id=completion.model_id,
            sql_from_model=sql,
            sql_executed=None,
            rejection=None,
            failure=None,
            result=None,
            model_output_truncated=completion.output_truncated,
        )
        if isinstance(verdict, Rejected):
            return replace(answer, rejection=verdict)
        outcome = run_query(conn, verdict.sql, source.limits)
    if isinstance(outcome, QueryFailure):
        return replace(answer, sql_executed=verdict.sql, failure=outcome)
    return replace(answer, sql_executed=verdict.sql, result=outcome)
