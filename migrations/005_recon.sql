-- migrate:up
-- Nightly reconciliation: one row per run and one per finding. The job only reports.

-- One row per job that must not run twice at once. The runner locks it with
-- FOR UPDATE NOWAIT for the length of its transaction.
CREATE TABLE job_locks (
    job_name text PRIMARY KEY
);
INSERT INTO job_locks (job_name) VALUES ('reconciliation');

CREATE TABLE recon_runs (
    id            bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    triggered_by  text        NOT NULL,
    status        text        NOT NULL CHECK (status IN ('ok', 'mismatch', 'errored')),
    started_at    timestamptz NOT NULL,
    finished_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    finding_count integer     NOT NULL DEFAULT 0,  -- every row in recon_mismatches
    problem_count integer     NOT NULL DEFAULT 0,  -- root causes only
    error         text,
    CONSTRAINT recon_runs_error_only_when_errored CHECK ((status = 'errored') = (error IS NOT NULL))
);

CREATE TABLE recon_mismatches (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id      bigint NOT NULL REFERENCES recon_runs (id),
    check_name  text   NOT NULL CHECK (check_name IN (
                    'global_balance', 'transfer_balance', 'stored_balance',
                    'overdraft', 'orphans')),
    entity_type text   NOT NULL CHECK (entity_type IN (
                    'ledger', 'transfer', 'account', 'ledger_entry')),
    entity_id   bigint,          -- null for the ledger as a whole
    expected    bigint NOT NULL,
    actual      bigint NOT NULL,
    details     jsonb  NOT NULL DEFAULT '{}',
    -- set on a symptom of another finding in the same run; null on a root cause
    explained_by_mismatch_id bigint REFERENCES recon_mismatches (id)
);
CREATE INDEX recon_mismatches_run_idx ON recon_mismatches (run_id);

-- A report is written once. UPDATE on job_locks stays: FOR UPDATE requires it.
REVOKE UPDATE ON recon_runs, recon_mismatches FROM ledger_app;
REVOKE INSERT ON job_locks FROM ledger_app;

-- migrate:down
DROP TABLE recon_mismatches, recon_runs, job_locks;
