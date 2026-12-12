# paisa-ledger

The backend of a UPI-style digital wallet, built on a double-entry ledger in PostgreSQL.
Money must never appear from nowhere, disappear, or move twice.

- **Double-entry ledger:** every rupee is a debit and a matching credit; the books always balance.
- **Safe under load:** row locks in a fixed order, so 100 concurrent spends from one wallet stay correct.
- **Exactly-once payments:** idempotency keys make client retries safe.
- **Nightly reconciliation:** the books are proven every night, and every mismatch is reported.
- **Fraud rules:** suspicious transfers are held for review.
- **Plain-English statement Q&A:** a local LLM (Ollama) parses the question; the answer comes from real ledger rows.

> **Status:** under active development. See [CHANGELOG.md](CHANGELOG.md) for released
> milestones and [docs/requirements-traceability.md](docs/requirements-traceability.md) for
> requirement-by-requirement evidence.

## Quick start

```bash
docker compose up --build
```

This starts PostgreSQL 17, runs the migrations, and brings up the API on
http://localhost:8000 (`GET /healthz`) plus the background worker. It also starts
Ollama and pulls `qwen2.5:3b-instruct`, about 2 GB on the first run. The money paths do not
depend on the LLM. To run without Ollama:

```bash
LLM_PROVIDER=mock docker compose up --build postgres migrate api worker
```

## API so far

Amounts are integer paise. User routes take `X-User-Id`; admin routes take `X-Admin-Token`.
Every `POST` also takes an `Idempotency-Key` header holding a UUID: a new one for each new
action, the same one when retrying it.

| Method and path | Does |
|---|---|
| `POST /users` | create a user |
| `POST /users/{id}/wallets` | open a wallet |
| `POST /wallets/{id}/topup` | money in |
| `POST /wallets/{id}/withdraw` | money out, plus the fee |
| `POST /transfers` | pay another wallet |
| `GET /transfers/{id}` | one transfer |
| `GET /wallets/{id}/balance` | current balance |
| `GET /wallets/{id}/statement?limit=&offset=` | entries, newest first |
| `POST /admin/transfers/{id}/reverse` | undo a transfer with a compensating one |

Interactive docs are at http://localhost:8000/docs.

What a `POST` with a key answers:

| Situation | Answer |
|---|---|
| first use of the key | the operation runs; its response is saved |
| same key, same request, again | the saved status and body, unchanged; nothing runs |
| same key, different path or body | `422 IDEMPOTENCY_KEY_REUSED` |
| same key while the first is still running | waits for it, then replays; after 5 s `409 IDEMPOTENCY_KEY_IN_PROGRESS` |
| no key, or not a UUID | `400 IDEMPOTENCY_KEY_REQUIRED` / `IDEMPOTENCY_KEY_INVALID` |

## Development

```bash
make db                   # postgres + migrations (dev and test databases)
make test                 # pytest against paisa_test
make lint                 # ruff
make verify-requirements  # tests + requirements compliance report
make isolation-lab        # regenerate docs/isolation.md from two psql sessions
make break-it             # naive vs serializable vs locked under load
make hooks                # pre-commit + commit-msg hooks
```

Requires Docker and [uv](https://docs.astral.sh/uv/). `make help` lists every target.

## Design decisions & trade-offs

The schema, cardinality and ER diagram are in [docs/schema.md](docs/schema.md).

### Do we store the balance or compute it?

Both. The ledger is the source of truth, and `accounts.balance` is updated in the same
transaction that writes the entries.

- **Storing it** makes a balance read a single row lookup, and lets a `CHECK` stop a wallet
  from going negative. The cost is that every transfer updates the wallet row, so a busy
  wallet becomes a point of contention, and the stored value could drift from the ledger.
  Reconciliation exists to catch that drift.
- **Computing it** can never disagree with the ledger, but each read sums the account's whole
  history, so it gets slower as the wallet is used, and there is no row to constrain.

### Why do wallets and system accounts share the same table?

Both are places money sits. One `accounts` table gives every ledger entry a single foreign
key target and lets one piece of code handle top-ups, payments, withdrawals and fees. The
price is nullable columns (`user_id`, `system_code`), which a `CHECK` ties to `kind`.

### Why are email and phone not the primary key?

We do not control them: people change phone numbers and email addresses, and numbers are
reissued to strangers. A primary key is copied into every referencing row and must never
change, so users get a generated `bigint` id, while email and phone are `UNIQUE`.

### Why a positive amount and a direction?

Every entry holds a positive amount and says `debit` or `credit`, instead of using signed
numbers. `CHECK (amount > 0)` is then enough to reject bad values, a sign mistake cannot
silently reverse a payment, and it reads like ordinary accounting. A balance is credits
minus debits, so `cash_in` goes negative as money enters: it mirrors what the wallets hold.

### Which isolation level, and why?

`READ COMMITTED` with `SELECT ... FOR UPDATE` on every account a transfer touches, taken in
ascending id order. Each rule is about rows known in advance, so locking them is enough, and
a waiting payment re-reads the committed balance instead of failing.

`SERIALIZABLE` would also be correct, but aborts conflicting transactions for the caller to
retry: with 1,000 concurrent payments from one wallet we measured about 19 retries per
payment and 9× the run time. See [docs/concurrency.md](docs/concurrency.md) and
[docs/isolation.md](docs/isolation.md). The price of locking is that a busy account is a
queue, which is most visible on the shared system accounts.

### How is a retry kept from paying twice?

The key is inserted into `idempotency_keys` in the same transaction as the money, before
anything else is written, under `UNIQUE (scope, key)`. A concurrent twin blocks on that
index entry until the first request commits, then replays its response. There is no
"check, then insert" gap, and no window where money has moved but the key is not saved.

A refusal such as `INSUFFICIENT_FUNDS` is an answer too: the work is rolled back to a
savepoint and the 4xx is saved, so a retry gets the same result even if funds have arrived
since. A crash, a server error or a lock timeout on a wallet (`409 WALLET_BUSY`) rolls back
the key with everything else, so the same key can be retried. Keys are scoped per user, with one shared
scope for admins and one for `POST /users`.

### How are mistakes corrected?

With a `reversal` transfer that points at the original, which is then marked `reversed`. A
transfer can be reversed once, a reversal cannot itself be reversed, and a reversal never
overdraws a wallet: if the money has been spent, it is refused. A withdrawal and its fee are
two transfers and are reversed separately.

## Assumptions

- An upstream gateway authenticates callers and sets `X-User-Id`. Admin routes use a shared
  token.
- A top-up is requested by the wallet's owner; there is no payment-gateway callback.
- A withdrawal costs a flat fee (`WITHDRAWAL_FEE_PAISE`, default ₹5), recorded as its own
  `fee` transfer linked to the withdrawal.
- A single transfer is capped at 10¹² paise.
- The idempotency responses in the table above are our own choice; the brief did not fix them.
  A request that fails validation (400) never claims its key.
- The lab-only `/lab/naive-transfer` endpoint takes no key: it exists to be unsafe.

## Stack

| Concern | Choice |
|---|---|
| Database | PostgreSQL 17. Migrations are plain SQL via [dbmate](https://github.com/amacneil/dbmate) |
| API | Python 3.13, FastAPI, psycopg 3 (async). Raw SQL, no ORM, so the money path stays visible |
| Worker | APScheduler (Asia/Kolkata) for nightly reconciliation, LLM flag explanations and key cleanup |
| LLM | Ollama behind a small interface, with a deterministic mock for tests and CI |
| Tests | pytest against a real Postgres. Every test is tagged with the requirement it proves |

## Requirements compliance

Every ask in the project brief has an ID in [`requirements.yaml`](requirements.yaml). Each
test declares what it proves with `@pytest.mark.req("…")`.
`scripts/check_requirements.py` combines the test results, file/doc checks and live SQL
checks into [docs/requirements-traceability.md](docs/requirements-traceability.md). CI fails
if a requirement from a released milestone regresses.

## Versioning

Commits follow [Conventional Commits](https://www.conventionalcommits.org/). Releases follow
[SemVer](https://semver.org/), with one minor version per milestone. See
[CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE)
