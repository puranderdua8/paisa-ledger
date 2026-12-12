-- migrate:up
-- Fraud rules and the flags they raise. Thresholds are data, so they change without a deploy.

CREATE TABLE risk_rules (
    code        text        PRIMARY KEY CHECK (code IN (
                    'LARGE_AMOUNT', 'VELOCITY', 'NEW_PAYEE_HIGH_VALUE', 'KYC_DAILY_LIMIT')),
    description text        NOT NULL,
    action      text        NOT NULL CHECK (action IN ('hold', 'flag')),
    enabled     boolean     NOT NULL DEFAULT true,
    params      jsonb       NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

INSERT INTO risk_rules (code, description, action, params) VALUES
    ('LARGE_AMOUNT', 'A single transfer above the threshold', 'hold',
     '{"threshold_paise": 5000000}'),
    ('VELOCITY', 'More than max_count outgoing transfers from a wallet within the window', 'hold',
     '{"max_count": 10, "window_minutes": 10}'),
    ('NEW_PAYEE_HIGH_VALUE', 'First payment to a wallet, above the threshold', 'flag',
     '{"threshold_paise": 1000000}'),
    ('KYC_DAILY_LIMIT', 'A user without verified KYC sending more than the limit in a day', 'hold',
     '{"limit_paise": 1000000}');

CREATE TABLE risk_flags (
    id           bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transfer_id  bigint      NOT NULL REFERENCES transfers (id),
    rule_code    text        NOT NULL REFERENCES risk_rules (code),
    action       text        NOT NULL CHECK (action IN ('hold', 'flag')),
    details      jsonb       NOT NULL DEFAULT '{}',  -- what the rule saw
    explanation  text,                               -- written later by the nightly job
    llm_label    text        CHECK (llm_label IN ('likely_ok', 'review', 'likely_fraud')),
    explained_at timestamptz,
    created_at   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT risk_flags_transfer_rule UNIQUE (transfer_id, rule_code),
    CONSTRAINT risk_flags_explained_together CHECK (
        (llm_label IS NULL) = (explanation IS NULL)
        AND (llm_label IS NULL) = (explained_at IS NULL))
);

-- The nightly job's work queue.
CREATE INDEX risk_flags_unexplained_idx ON risk_flags (created_at) WHERE llm_label IS NULL;

-- The application tunes rules and explains flags; it can neither add a rule nor rewrite
-- what a rule saw.
REVOKE INSERT, UPDATE ON risk_rules FROM ledger_app;
GRANT UPDATE (enabled, params, updated_at) ON risk_rules TO ledger_app;
REVOKE UPDATE ON risk_flags FROM ledger_app;
GRANT UPDATE (explanation, llm_label, explained_at) ON risk_flags TO ledger_app;

-- migrate:down
DROP TABLE risk_flags, risk_rules;
