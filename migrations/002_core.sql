-- migrate:up
-- Core double-entry schema. All money is BIGINT paise (1 INR = 100 paise).

CREATE TYPE kyc_status      AS ENUM ('pending', 'verified', 'rejected');
CREATE TYPE account_kind    AS ENUM ('user_wallet', 'system');
CREATE TYPE account_status  AS ENUM ('active', 'frozen', 'closed');
CREATE TYPE transfer_type   AS ENUM ('topup', 'p2p', 'withdrawal', 'fee', 'reversal');
CREATE TYPE transfer_status AS ENUM ('held', 'posted', 'rejected', 'reversed');
CREATE TYPE entry_direction AS ENUM ('debit', 'credit');

CREATE TABLE users (
    id         bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name       text        NOT NULL CHECK (btrim(name) <> ''),
    email      citext      NOT NULL UNIQUE,
    phone      text        NOT NULL UNIQUE CHECK (phone ~ '^\+[1-9][0-9]{7,14}$'),
    kyc_status kyc_status  NOT NULL DEFAULT 'pending',
    created_at timestamptz NOT NULL DEFAULT now()
);

-- User wallets and system accounts share one table, so every ledger entry has one
-- kind of target and the transfer code is the same for all of them.
CREATE TABLE accounts (
    id          bigint         GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id     bigint         REFERENCES users (id),
    kind        account_kind   NOT NULL,
    system_code text           UNIQUE,
    label       text           NOT NULL CHECK (btrim(label) <> ''),
    currency    text           NOT NULL DEFAULT 'INR' CHECK (currency = 'INR'),
    balance     bigint         NOT NULL DEFAULT 0,
    status      account_status NOT NULL DEFAULT 'active',
    created_at  timestamptz    NOT NULL DEFAULT now(),
    CONSTRAINT accounts_wallet_label_key UNIQUE (user_id, label),
    CONSTRAINT accounts_owner_matches_kind CHECK (
        (kind = 'user_wallet' AND user_id IS NOT NULL AND system_code IS NULL)
        OR (kind = 'system' AND user_id IS NULL AND system_code IS NOT NULL
            AND system_code IN ('cash_in', 'cash_out', 'fee_revenue'))
    ),
    -- A user can never overdraw; system accounts mirror the outside world and may.
    CONSTRAINT accounts_wallet_not_negative CHECK (kind = 'system' OR balance >= 0)
);

CREATE TABLE transfers (
    id                   bigint          GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    type                 transfer_type   NOT NULL,
    status               transfer_status NOT NULL,
    amount               bigint          NOT NULL CHECK (amount > 0),
    from_account_id      bigint          NOT NULL REFERENCES accounts (id),
    to_account_id        bigint          NOT NULL REFERENCES accounts (id),
    note                 text            CHECK (char_length(note) <= 280),
    initiated_by         text            NOT NULL,
    parent_transfer_id   bigint          REFERENCES transfers (id),
    reverses_transfer_id bigint          UNIQUE REFERENCES transfers (id),
    created_at           timestamptz     NOT NULL DEFAULT now(),
    posted_at            timestamptz,
    CONSTRAINT transfers_distinct_accounts CHECK (from_account_id <> to_account_id),
    CONSTRAINT transfers_reversal_has_original
        CHECK ((type = 'reversal') = (reverses_transfer_id IS NOT NULL)),
    CONSTRAINT transfers_posted_at_matches_status
        CHECK ((status IN ('posted', 'reversed')) = (posted_at IS NOT NULL))
);

-- Positive amount plus a direction. An account's balance is credits minus debits.
CREATE TABLE ledger_entries (
    id          bigint          GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transfer_id bigint          NOT NULL REFERENCES transfers (id),
    account_id  bigint          NOT NULL REFERENCES accounts (id),
    direction   entry_direction NOT NULL,
    amount      bigint          NOT NULL CHECK (amount > 0),
    created_at  timestamptz     NOT NULL DEFAULT now()
);

-- Audit trail. Rows are written only by a trigger on transfers (003).
CREATE TABLE transfer_status_history (
    id          bigint          GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transfer_id bigint          NOT NULL REFERENCES transfers (id),
    from_status transfer_status,
    to_status   transfer_status NOT NULL,
    changed_by  text            NOT NULL,
    reason      text,
    changed_at  timestamptz     NOT NULL DEFAULT now()
);

CREATE TABLE idempotency_keys (
    id            bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id       bigint      REFERENCES users (id),
    scope         text        NOT NULL,
    key           uuid        NOT NULL,
    method        text        NOT NULL,
    path          text        NOT NULL,
    request_hash  char(64)    NOT NULL CHECK (request_hash ~ '^[0-9a-f]{64}$'),
    status        text        NOT NULL DEFAULT 'in_progress'
                              CHECK (status IN ('in_progress', 'completed')),
    response_code integer,
    response_body jsonb,
    transfer_id   bigint      REFERENCES transfers (id),
    created_at    timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT idempotency_keys_scope_key UNIQUE (scope, key),
    CONSTRAINT idempotency_keys_scope_matches_user CHECK (
        (user_id IS NULL AND scope IN ('admin', 'public'))
        OR (user_id IS NOT NULL AND scope = 'user:' || user_id)
    ),
    CONSTRAINT idempotency_keys_completed_has_response CHECK (
        status <> 'completed' OR (response_code IS NOT NULL AND response_body IS NOT NULL)
    )
);

-- One index per real query. Each one adds work to every insert.
CREATE INDEX ledger_entries_account_time_idx
    ON ledger_entries (account_id, created_at DESC, id DESC);           -- statements
CREATE INDEX ledger_entries_transfer_idx
    ON ledger_entries (transfer_id);                                    -- balance check, recon
CREATE INDEX transfers_from_time_idx
    ON transfers (from_account_id, created_at) INCLUDE (amount, to_account_id);  -- fraud rules
CREATE INDEX transfers_held_idx
    ON transfers (created_at) WHERE status = 'held';                    -- admin review queue
CREATE INDEX transfer_status_history_transfer_idx
    ON transfer_status_history (transfer_id);                           -- audit lookup

-- Least privilege for the application role. It starts with SELECT, INSERT, UPDATE on
-- every table (db/init/01-roles.sql) and is narrowed here.
REVOKE UPDATE ON ledger_entries FROM ledger_app;
REVOKE INSERT, UPDATE ON transfer_status_history FROM ledger_app;
REVOKE UPDATE ON accounts, transfers FROM ledger_app;
GRANT UPDATE (balance, status) ON accounts TO ledger_app;
GRANT UPDATE (status, posted_at) ON transfers TO ledger_app;
GRANT DELETE ON idempotency_keys TO ledger_app;                         -- expired keys
REVOKE INSERT, UPDATE ON schema_migrations FROM ledger_app;

-- migrate:down
DROP TABLE idempotency_keys, transfer_status_history, ledger_entries, transfers, accounts, users;
DROP TYPE entry_direction, transfer_status, transfer_type, account_status, account_kind, kyc_status;
