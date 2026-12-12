# paisa-ledger

The backend of a UPI-style digital wallet, built on a double-entry ledger in PostgreSQL.
Money must never appear from nowhere, disappear, or move twice.

- **Double-entry ledger:** every rupee is a debit and a matching credit; the books always balance.
- **Safe under load:** row locks in a fixed order, so 100 concurrent spends from one wallet stay correct.
- **Exactly-once payments:** idempotency keys make client retries safe.
- **Nightly reconciliation:** the books are proven every night, and every mismatch is reported.
- **Fraud rules:** suspicious transfers are held for review.
- **Plain-English statement Q&A:** a local LLM (Ollama) parses the question; the answer comes from real ledger rows.

Every requirement of the project brief is listed with its evidence in
[docs/requirements-traceability.md](docs/requirements-traceability.md).

## Demo video

[**Watch the demo**](docs/demo.mp4) (3½ minutes, no sound): one transfer end to end, a retry,
a held transfer and its release, a reconciliation run and a plain-English question, typed and
run against a live stack. [docs/demo.md](docs/demo.md) shows how to run the same story yourself.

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

Then, in another terminal, see a payment, a retry, a held transfer, a reconciliation run and
a statement question, end to end:

```bash
scripts/demo.sh
```

It needs `curl`, `jq` and `uuidgen`. [docs/demo.md](docs/demo.md) explains each step.

## Run every test

```bash
make test-docker
```

From a fresh clone, this one command starts PostgreSQL, builds the schema in an empty test
database and runs the whole suite in a container. It needs only Docker and `make`: no Python
and no model. The stampede, idempotency, reconciliation and prompt-injection tests are all in
it, and CI runs the same suite on every change. Tests that need a real model are skipped.

## How it fits together

```mermaid
flowchart LR
  client -->|HTTP| api[API<br>FastAPI]
  api --> db[(PostgreSQL 17<br>ledger + constraints)]
  worker[Worker<br>nightly job] --> db
  api -. question only .-> llm[Ollama]
  worker -. flagged transfers .-> llm
```

The rules that protect money are in the database first: `CHECK` constraints, an append-only
ledger, a balance check that runs at commit, and an application role that can change very
little. The application is the second line of defence. The money path itself is one file,
[`app/ledger/transfer_service.py`](app/ledger/transfer_service.py), with every statement,
transaction boundary and lock written out.

## Seeing the claims for yourself

| Claim | Run | Look at |
|---|---|---|
| parallel spends cannot overdraw | `make db && make test ARGS=tests/test_stampede.py` | ₹500, 100 × ₹10 at once: exactly 50 succeed, 20 times over |
| without the locks they can | `make break-it` | [docs/concurrency.md](docs/concurrency.md) |
| a retry pays once | `make test ARGS=tests/test_idempotency.py` | 5 sequential and 10 parallel requests make 1 transfer |
| reconciliation finds damage | `make seed recon && make corrupt recon` | 3 corruptions, `problem_count` 3 (damages the dev database for good) |
| a hostile note cannot leak data | `make test ARGS=tests/test_statement_qa.py` | the answer covers only the caller's rows |

The `make` targets after the first row assume `make db` has run.

## API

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
| `GET /wallets/{id}/statement?limit=&offset=` or `?cursor=` | entries, newest first |
| `POST /users/{id}/statement/ask` | a question about your statement, in plain English |
| `GET /admin/transfers?status=held` | transfers waiting for review, with their flags |
| `POST /admin/transfers/{id}/release` or `/reject` | decide a held transfer |
| `POST /admin/transfers/{id}/reverse` | undo a transfer with a compensating one |
| `PATCH /admin/risk-rules/{code}` | change a fraud rule's thresholds, or turn it off |
| `POST /admin/reconciliation/run` | check the books now |
| `GET /admin/reconciliation/runs/{id}` | one run and everything it found |

Interactive docs are at http://localhost:8000/docs.

What a `POST` with a key answers:

| Situation | Answer |
|---|---|
| first use of the key | the operation runs; its response is saved |
| same key, same request, again | the saved status and body, unchanged; nothing runs |
| same key, different path or body | `422 IDEMPOTENCY_KEY_REUSED` |
| same key while the first is still running | waits for it, then replays; after 5 s `409 IDEMPOTENCY_KEY_IN_PROGRESS` |
| no key, or not a UUID | `400 IDEMPOTENCY_KEY_REQUIRED` / `IDEMPOTENCY_KEY_INVALID` |

## Fraud rules

Every top-up, payment and withdrawal is checked inside its own transaction, after the wallet
rows are locked, so parallel requests cannot slip under a limit together.

| Rule | Trips when | Then | Applies to |
|---|---|---|---|
| `LARGE_AMOUNT` | above ₹50,000 | held | top-up, payment, withdrawal |
| `VELOCITY` | more than 10 outgoing from a wallet in 10 minutes | held | payment, withdrawal |
| `NEW_PAYEE_HIGH_VALUE` | first payment to that wallet, above ₹10,000 | flagged, still paid | payment |
| `KYC_DAILY_LIMIT` | KYC not verified and over ₹10,000 sent today (IST) | held | payment, withdrawal |

The numbers live in `risk_rules` and are changed with `PATCH`. New users have unverified
KYC, and there is no verification endpoint, so the daily limit applies to everyone the API
creates.

A `held` transfer is recorded and audited but writes no ledger entries. An admin then
releases it, which locks the wallets again and re-checks the balance, or rejects it. A held
withdrawal holds its fee with it.

Each night the worker asks the model to explain new flags in two sentences and label them
`likely_ok`, `review` or `likely_fraud`. The label is advice to the reviewer: it never
releases, rejects or holds anything. Rule timings are in
[docs/performance.md](docs/performance.md).

## Statement questions

```bash
curl -X POST localhost:8000/users/1/statement/ask -H 'X-User-Id: 1' \
  -H "Idempotency-Key: $(uuidgen)" -H 'Content-Type: application/json' \
  -d '{"question": "How much did I pay Ravi last month?"}'
```

Four kinds of question are answered: how much you **spent**, how much you **received**, how
much you **paid a named person**, and your **largest payment**, each in a period. "Spent" is
payments, withdrawals and fees. "Received" is payments from other people, not top-ups.
Reversed transfers, held transfers and moves between your own wallets do not count.

The reply carries the amount in paise, a sentence built by code, up to 100 transfer ids
(with the full count) and how the question was understood.

1. The model is sent only the question and today's date, and returns an intent as JSON.
2. The intent must pass strict validation. Anything else is `422 UNSUPPORTED_QUESTION`.
3. A fixed, parameterised query for that kind runs over ledger entries of the caller's own
   wallets. A name is looked up only among people the caller has paid or been paid by.

The model writes no SQL and never sees a row, a note or a name from the database, so a
malicious transfer note has nothing to reach. A wrong or hijacked model can at worst
misread your own question; `interpreted_as` shows you how it did.

A small local model does misread periods sometimes. The most common case, a question that
names no period being read as today or this month, is settled in code: it always covers all
time. The ten samples in
[`tests/fixtures/qa_samples.yaml`](tests/fixtures/qa_samples.yaml) run against the mock in
CI; `LIVE_LLM=1 uv run pytest -m live_llm` runs them against a real Ollama. If Ollama is
down, the endpoint answers `503 LLM_UNAVAILABLE` and payments carry on.

## Reconciliation

The worker checks the books every night at 02:00 India time (`RECON_CRON`). Five SQL checks
in [`app/recon/checks/`](app/recon/checks) ask whether:

1. debits equal credits across the whole ledger;
2. every transfer's entries are exactly what the transfer says;
3. every stored balance equals the one derived from the entries;
4. no wallet is below zero according to its entries;
5. there is no entry without a transfer, and no posted transfer without entries.

To watch it catch something, against the development database:

```bash
make db
make seed      # 1,000 users, 2,000 wallets, 100,000 transfers
make recon     # status "ok"
make corrupt   # alters one entry, deletes another, edits one balance. No undo.
make recon     # problem_count 3; exits non-zero
```

`make down` keeps the database. `docker compose down -v` throws it away, damage and all.
Query plans and timings on a million entries are in [docs/performance.md](docs/performance.md).

## Development

```bash
make db                   # postgres + migrations (dev and test databases)
make test                 # pytest against paisa_test
make test-docker          # the same, in a container, from a fresh clone
make lint                 # ruff
make verify-requirements  # tests + requirements compliance report
make seed                 # load sample data into the development database
make recon                # reconcile it once
make perf                 # regenerate docs/performance.md (about 5 minutes)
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

### Why is reconciliation one `REPEATABLE READ` transaction?

The checks compare different tables. Under `READ COMMITTED` each statement would see a newer
database, so a payment committing between two checks could look like missing money. In one
`REPEATABLE READ` transaction all five see the same instant, and they take no locks that
payments wait for. A row in `job_locks`, taken with `FOR UPDATE NOWAIT`, stops two runs
overlapping.

### Why does one bad entry count as one problem?

Changing one amount also unbalances the global totals and makes that account's stored
balance look wrong. All of these are saved, but a finding that another one fully explains
points at it (`explained_by_mismatch_id`), and `problem_count` counts only the root causes.
A balance that was also edited by hand does not add up that way, so it stays its own problem.

The job never repairs anything: which side is wrong is a decision for a person.

### Why do rules run inside the transaction?

A check made before the transaction could be passed by many parallel requests at once. Under
the wallet lock, each payment sees every earlier one. The daily limit is per user rather than
per wallet, so it also locks an unverified user's row. The price is that rule queries lengthen
the time the wallet is locked.

### Why does a held transfer not reserve the money?

A hold moves nothing, so there is nothing to undo if it is rejected. The cost is that the
money can be spent while the transfer waits; release then finds too little and rejects it.
Card-style reservations would need a `reserved` column beside the balance.

## Assumptions

- An upstream gateway authenticates callers and sets `X-User-Id`. Admin routes use a shared
  token.
- A top-up is requested by the wallet's owner; there is no payment-gateway callback.
- A withdrawal costs a flat fee (`WITHDRAWAL_FEE_PAISE`, default ₹5), recorded as its own
  `fee` transfer linked to the withdrawal.
- A single transfer is capped at 10¹² paise.
- The idempotency responses in the table above are our own choice; the brief did not fix them.
  A request that fails validation (400) never claims its key.
- "Three problems" after three corruptions means three root causes; the symptoms are still
  listed.
- `POST /admin/reconciliation/run` waits for the run and returns the report. A second caller
  while one is running gets `409 RECON_ALREADY_RUNNING`.
- The lab-only `/lab/naive-transfer` endpoint takes no key: it exists to be unsafe.
- The brief did not fix the fraud rules, their thresholds or the four question types; the
  ones above are our own choice.
- Held transfers count towards the velocity and daily limits; rejected ones do not.
- Releasing a held transfer overrides the rules; they are not run again.
- Releasing a transfer the wallet can no longer cover rejects it, with status `200` and
  `status: "rejected"`.
- Reversals and fees are not checked by the rules: they are not the user's own decision.

## What's next

Roughly in the order a real launch would need them:

- **Real authentication**, in place of the trusted `X-User-Id` header and shared admin token,
  with per-reviewer identities in the audit trail.
- **A KYC verification flow**, so that the daily limit can be lifted for a user.
- **Fund reservation for held transfers**, so that release cannot find the money gone.
- **A payment-gateway callback for top-ups and withdrawals**, itself idempotent, instead of
  the owner asking for them.
- **Less contention on system accounts:** every top-up locks `cash_in`. Splitting it into
  several sub-accounts, or posting to it asynchronously, would remove that queue.
- **Operations:** rate limits, metrics, and an alert when reconciliation finds anything.
- **Growth:** partition the ledger by time, then shard by user, with cross-shard payments as
  a saga through suspense accounts.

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
