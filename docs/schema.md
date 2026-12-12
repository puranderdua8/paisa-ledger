# Schema

Migrations in [`migrations/`](../migrations) build everything below from an empty database.

## Nouns: table or not

| Noun | Table? | Why |
|---|---|---|
| User | `users` | Has its own identity, contact details and KYC status. |
| Wallet | `accounts` (`kind = 'user_wallet'`) | Holds a balance; a user can have several. |
| System account | `accounts` (`kind = 'system'`) | `cash_in`, `cash_out`, `fee_revenue`. Behaves like a wallet in the ledger. |
| Transfer | `transfers` | The business event: who, how much, what state. |
| Ledger entry | `ledger_entries` | One side of a transfer. The source of truth for money. |
| Status change | `transfer_status_history` | The audit trail needs who and when for every change. |
| Idempotency key | `idempotency_keys` | Must outlive the request so a retry can replay the response. |
| Currency | no | Only INR. A `CHECK` on `accounts.currency` is enough. |
| Balance | no, a column | `accounts.balance`, always derivable from the entries. |
| Statement | no | A query over `ledger_entries`; storing it would duplicate the ledger. |
| Top-up, withdrawal, fee, reversal | no | Values of `transfers.type`. They share every column and rule. |
| Reconciliation run | `recon_runs` | When it ran, who asked and how it ended. |
| Mismatch | `recon_mismatches` | One per finding, so a report can be read later. |
| Job lock | `job_locks` | A row to lock, so a job cannot overlap itself. |
| Fraud rule | `risk_rules` | Thresholds and on/off switches change without a deploy. |
| Fraud flag | `risk_flags` | One per rule a transfer tripped, with what the rule saw and its explanation. |
| Question, answer | no | Answered from the ledger on request; only the idempotency key keeps the reply. |

## Cardinality

| Relationship | From one side | From the other side | Foreign key lives in |
|---|---|---|---|
| user – account | a user has 0..n wallets | a wallet has exactly 1 user; a system account has none | `accounts.user_id` (nullable) |
| account – transfer | an account is the source or destination of 0..n transfers | a transfer has exactly 1 source and 1 destination | `transfers.from_account_id`, `to_account_id` |
| transfer – ledger entry | a posted transfer has exactly 2 entries; a held or rejected one has 0 | an entry belongs to exactly 1 transfer | `ledger_entries.transfer_id` |
| account – ledger entry | an account has 0..n entries | an entry touches exactly 1 account | `ledger_entries.account_id` |
| transfer – status change | a transfer has 1..n changes | a change belongs to 1 transfer | `transfer_status_history.transfer_id` |
| transfer – reversal | a transfer is reversed at most once | a reversal reverses exactly 1 transfer | `transfers.reverses_transfer_id` (unique) |
| transfer – fee | a transfer may have child fee transfers | a fee has at most 1 parent | `transfers.parent_transfer_id` |
| run – mismatch | a run has 0..n mismatches | a mismatch belongs to 1 run | `recon_mismatches.run_id` |
| mismatch – mismatch | a root cause explains 0..n symptoms | a symptom is explained by at most 1 | `recon_mismatches.explained_by_mismatch_id` |
| transfer – flag | a transfer has 0..n flags, at most one per rule | a flag belongs to 1 transfer | `risk_flags.transfer_id` |
| rule – flag | a rule raises 0..n flags | a flag comes from 1 rule | `risk_flags.rule_code` |
| user – idempotency key | a user has 0..n keys | a key belongs to 1 user, or to the `admin` / `public` scope | `idempotency_keys.user_id` (nullable) |

## ER diagram

```mermaid
erDiagram
    users ||--o{ accounts : owns
    users |o--o{ idempotency_keys : sends
    recon_runs ||--o{ recon_mismatches : finds
    transfers ||--o{ risk_flags : "flagged by"
    risk_rules ||--o{ risk_flags : raises
    recon_mismatches |o--o{ recon_mismatches : explains
    accounts ||--o{ transfers : "source of"
    accounts ||--o{ transfers : "destination of"
    accounts ||--o{ ledger_entries : "moves on"
    transfers ||--o{ ledger_entries : writes
    transfers ||--|{ transfer_status_history : "audited by"
    transfers |o--o| transfers : reverses
    transfers |o--o{ transfers : "charges fee"
    transfers |o--o{ idempotency_keys : "created under"

    users {
        bigint id PK
        text name
        citext email UK
        text phone UK
        kyc_status kyc_status
    }
    accounts {
        bigint id PK
        bigint user_id FK "null for system accounts"
        account_kind kind
        text system_code UK
        text label
        text currency "always INR"
        bigint balance "paise"
        account_status status
    }
    transfers {
        bigint id PK
        transfer_type type
        transfer_status status
        bigint amount "paise, > 0"
        bigint from_account_id FK
        bigint to_account_id FK
        bigint parent_transfer_id FK
        bigint reverses_transfer_id FK, UK
        timestamptz created_at
        timestamptz posted_at
    }
    ledger_entries {
        bigint id PK
        bigint transfer_id FK
        bigint account_id FK
        entry_direction direction
        bigint amount "paise, > 0"
        timestamptz created_at
    }
    risk_rules {
        text code PK
        text action "hold or flag"
        boolean enabled
        jsonb params
    }
    risk_flags {
        bigint id PK
        bigint transfer_id FK "unique with rule_code"
        text rule_code FK
        jsonb details
        text explanation
        text llm_label
    }
    transfer_status_history {
        bigint id PK
        bigint transfer_id FK
        transfer_status from_status
        transfer_status to_status
        text changed_by
        text reason
        timestamptz changed_at
    }
    idempotency_keys {
        bigint id PK
        bigint user_id FK
        text scope "unique with key"
        uuid key
        text request_hash
        text status
        int response_code
        jsonb response_body
    }
```

## Invariants the database enforces

| Invariant | How |
|---|---|
| Money is whole paise | `BIGINT` columns only |
| Ledger amounts are positive | `CHECK (amount > 0)` plus a `direction` column |
| A wallet never goes below zero | `CHECK (kind = 'system' OR balance >= 0)` |
| A posted transfer balances | Deferred constraint trigger: one debit on the source and one credit on the destination, each equal to the transfer amount, checked at `COMMIT` |
| A held or rejected transfer moves nothing | Same trigger: no entries allowed |
| The ledger is append-only | Trigger rejects `UPDATE`, `DELETE`, `TRUNCATE`; `ledger_app` also lacks the privilege |
| A transfer's facts never change | Trigger allows only `held → posted`, `held → rejected`, `posted → reversed` |
| Every status change is audited | Trigger writes the history and refuses the change unless `app.actor` is set |
| The audit trail cannot be forged | `ledger_app` cannot write it; only the `SECURITY DEFINER` trigger does |
| One response per idempotency key | `UNIQUE (scope, key)` |

The database does not check that `accounts.balance` matches the entries. The transfer code
keeps them in step inside one transaction, and nightly reconciliation verifies it.

## Indexes

Each index serves a real query, and each one makes every insert slower.

| Index | Query |
|---|---|
| `ledger_entries (account_id, created_at DESC, id DESC)` | Statement, newest first, and cursor pagination |
| `ledger_entries (transfer_id)` | Balance check at commit, reconciliation |
| `transfers (from_account_id, created_at) INCLUDE (amount, to_account_id)` | Velocity and daily-limit rules |
| `transfers (created_at) WHERE status = 'held'` | Admin review queue |
| `transfer_status_history (transfer_id)` | Audit lookup for one transfer |
| `risk_flags (created_at) WHERE llm_label IS NULL` | Nightly explanation queue |
| `risk_flags (transfer_id, rule_code)` unique | Flags of a transfer |
