"""The baseline (ADR 0013): plain schema, question and hint in one prompt, one attempt.

This is M1's single-attempt flow, kept unchanged so the agent has something fixed to be
compared with: the schema is column names and types only (sqlwarden.schema_info), there
is no linking and no repair, and no model chain: one given model, which the source's
data policy must allow (design 5.2). It goes through the same audit log and run_query tool as
the agent, so the comparison is between prompts and loops, not between safety setups.

Every request is recorded in the audit log before anything else happens, and every
model call and attempt after it. If a write fails, AuditUnavailable propagates: nothing
runs, or no result is returned (ADR 0009).
"""

from uuid import uuid4

from sqlwarden.answer import Answer, SourceNotAllowed, call_model, check_source_allowed
from sqlwarden.audit import AuditLog, RequestRecord
from sqlwarden.config import Config
from sqlwarden.prompt import build_prompt, extract_sql
from sqlwarden.providers.base import Provider
from sqlwarden.tool import open_query_tool


def answer_baseline(
    config: Config,
    source_name: str,
    question: str,
    provider: Provider,
    audit: AuditLog,
    evidence: str | None = None,
    entry_point: str = "cli",
) -> Answer:
    source = config.data_source(source_name)
    check_source_allowed(config, source)
    if provider.model_id not in {m.id for m in config.allowed_models(source)}:
        raise SourceNotAllowed(
            f"data source {source.name!r}: its data policy does not allow {provider.model_id}"
        )
    request_id = uuid4()
    audit.write(RequestRecord(request_id, entry_point, source.name, question, config.config_hash()))
    with open_query_tool(source, audit, request_id) as tool:
        schema = tool.plain_schema()
        prompt = build_prompt(schema, question, evidence)
        completion, call, step_id = call_model(
            config, provider, prompt, "generate", audit, request_id
        )
        attempt = tool.run_query(extract_sql(completion.text), 1, parent_step_id=step_id)
    return Answer(request_id, source.name, (call,), (attempt,))
