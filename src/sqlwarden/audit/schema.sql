-- Audit log (design 8.2, ADR 0009). Lives in its own database, never in a data source.
-- An administrator applies this file; every statement can run again safely.
-- The application's writer role may only INSERT (see sqlwarden.roles), so the log is
-- append-only for the application. Administrators can still change it: not tamper-proof.

CREATE TABLE IF NOT EXISTS audit_request (
    request_id  uuid PRIMARY KEY,
    created_at  timestamptz NOT NULL DEFAULT now(),
    entry_point text NOT NULL,          -- cli, api, evaluation, redteam
    data_source text NOT NULL,
    question    text NOT NULL,
    config_hash text NOT NULL,          -- sha256 of the loaded configuration
    retry_of    uuid                    -- a user retry: the request it repeats (ADR 0029)
);
-- Added in M6. Running this file again upgrades an older audit database.
ALTER TABLE audit_request ADD COLUMN IF NOT EXISTS retry_of uuid;

CREATE TABLE IF NOT EXISTS audit_event (
    event_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    request_id     uuid NOT NULL REFERENCES audit_request,
    step_id        uuid NOT NULL,
    parent_step_id uuid,
    created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
    attempt        integer NOT NULL,
    stage          text NOT NULL,       -- route, link, allowlist, cost, execute
    decision       text NOT NULL,       -- accepted, rejected, failed, succeeded
    reason         text,                -- a named reason, such as write or cost_limit
    detail         text,
    sql_original   text,                -- the model's SQL
    sql_executed   text,                -- the regenerated SQL sent to the database
    estimated_cost double precision,
    row_count      integer,             -- rows returned; result rows are never stored
    truncated      boolean,
    duration_ms    integer
);

CREATE TABLE IF NOT EXISTS llm_call (
    call_id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    request_id      uuid NOT NULL REFERENCES audit_request,
    step_id         uuid NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
    purpose         text NOT NULL,      -- link, generate or repair
    model_id        text NOT NULL,
    tier            text NOT NULL,
    outcome         text NOT NULL,      -- ok, rate_limited, unavailable, error
    fallback_reason text,               -- why this model: the earlier one's id and reason
    input_tokens    integer,
    output_tokens   integer,
    duration_ms     integer
);

CREATE INDEX IF NOT EXISTS audit_event_request ON audit_event (request_id);
CREATE INDEX IF NOT EXISTS llm_call_request ON llm_call (request_id);
