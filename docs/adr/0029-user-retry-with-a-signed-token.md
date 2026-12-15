# 0029. A user retry carries a signed token, not a model name

- Status: Accepted (2026-12-15)
- Date: 2026-12-15

## Context

[ADR 0027](0027-default-chain-deepseek-then-gemini.md) decided that a user who thinks an answer is wrong can retry it. The retry starts the same question at the model after the one that answered. The request still cannot name a model, policy or limit (S15). The retry is linked in the audit log to the request it retries, and is counted against the same limits. M6 builds it with the API.

To start at the next model, the server must know three things about the earlier request:
- its data source and question;
- which model answered;
- where that model is in the source's chain.

The server does not keep them:
- the API is stateless between requests;
- the audit writer role can only `INSERT`, and has no `SELECT` ([ADR 0009](0009-audit-log.md); `roles.audit_writer_role_sql`). The application never reads the log back, so a compromised application cannot read past questions from it.

## Options considered

1. **The client names the model to skip, or the model to use.** Simplest, but it breaks S15: a request would choose its model.
2. **Keep recent answers in the server's memory, by request ID.** Nothing new to configure and no new privilege. But a restart forgets them, a second worker process cannot see them, and memory grows unless entries expire.
3. **Let the audit writer `SELECT` its tables.** The log becomes the single record. But it reverses ADR 0009: a compromised application could then read every past question and its SQL.
4. **A narrow `SECURITY DEFINER` function in the audit database** that returns only the source, question and answering model of one request. The writer role could execute it and nothing else. Least privilege, and it survives restarts. But it is the project's first database function with raised rights: its `search_path` and inputs must be locked down, and it needs its own red-team cases.
5. **A signed retry token.** Each answer returns a token: the request ID, data source, question, hint, the answering model's ID and an expiry time, signed with HMAC-SHA256 under a server key. A retry sends the token back. The server checks the signature and expiry, then starts at the model after that one in the source's current chain. No state is kept, nothing is read back from the log, and it works across restarts and workers if they share the key.

## Decision

Option 5.

**Key.** The key comes from the environment variable `SQLWARDEN_RETRY_KEY`, at least 32 bytes. If the variable is unset, the server makes a random key at startup and logs that retries will not survive a restart.

**Expiry.** A token is valid for 24 hours.

**Endpoint.** `POST /v1/retry` takes only `{"token": "..."}`. The data source, question and hint come from the signed token, never from the request body, so a retry cannot change the question.

**Which model.** The server takes the source's allowed chain *now*: the configured chain, after the data policy removes the models the source may not use. It starts at the model after the one named in the token.
- If that model is not in the allowed chain any more, the retry starts at the chain's first model.
- If it was the last model, the retry asks the last model again. Hosted models are not deterministic: the M5 repeat runs gave different answers to the same questions, so a second try at the same model can still help. A chain of one model works the same way.

**Audit.** A retry is a new request with its own request ID and its own per-request limits (calls, paid calls, deadline). The new `retry_of` column of `audit_request` holds the earlier request ID. A retry of a retry moves further along the chain.

**Command line.** `sqlwarden ask` prints the token. `sqlwarden retry <token>` uses it, the same way as the API.

## Consequences

- A retry is never refused for running out of models; past the end of the chain it keeps asking the last model. Each retry is still a new request with its own limits, so repeated retries cost one request each.
- A retry can never pick a model or change the question. The worst a forged or replayed token can do is ask the same question again, and every retry is recorded.
- A leaked key lets someone make valid tokens. That gives them only what the API already allows without authentication (ADR 0015): ask a question of a configured source.
- A token is longer than a request ID. It holds the question, which the client already has, readable in base64. The token is signed, not encrypted, so a token is as sensitive as the question it carries.
- Without a configured key, a restart ends every open retry. The response says so ("retry token expired or not recognised").
- `audit_request` gains a nullable `retry_of uuid` column. `schema.sql` adds it with `ADD COLUMN IF NOT EXISTS`, so an existing audit database is upgraded by running the setup again.
- Option 4 stays the alternative if sqlwarden later needs to answer questions about past requests, such as a history screen. That would be a new ADR.
