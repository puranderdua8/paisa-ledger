# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- The demo video (`docs/demo.mp4`), and the one command that runs every test
  (`make test-docker`), both in the README.

## [1.0.1] - 2026-12-12

### Fixed
- A statement question that names no period, such as "What have I received in total?", is now
  answered over all time. The default model often read it as today or this month.

## [1.0.0] - 2026-12-12

### Added
- `scripts/demo.sh`, an end-to-end run of a payment, a retry, a held transfer and its release,
  reconciliation and a statement question, with a walkthrough in `docs/demo.md`. CI runs it
  against the compose stack.
- README: how the parts fit together, how to check each claim, and what comes next.
- The mock model answers the demo's question, so the demo runs without Ollama.

## [0.5.0] - 2026-12-12

### Added
- Fraud rules run inside the transfer transaction: large amount, velocity, first large payment
  to a payee, and a daily limit without verified KYC. Thresholds live in `risk_rules` and can be
  changed with `PATCH /admin/risk-rules/{code}`.
- Admin review of held transfers: `GET /admin/transfers?status=held`, `release` and `reject`.
- `POST /users/{id}/statement/ask`: four kinds of plain-English question, parsed by a local
  model and answered by fixed SQL over the caller's own ledger entries.
- Nightly explanation and label for each new fraud flag, which changes no transfer.
- A model interface with an Ollama client and an offline mock.
- Fraud-rule timings and index write cost in `docs/performance.md`.

### Changed
- A payment, top-up or withdrawal can now answer with `status: "held"`, having moved no money.

## [0.4.0] - 2026-12-12

### Added
- Nightly reconciliation in the worker, and `POST /admin/reconciliation/run` with
  `GET /admin/reconciliation/runs/{id}`: five SQL checks in one `REPEATABLE READ` transaction,
  one run at a time. It saves what it finds, links symptoms to their root cause, and repairs
  nothing.
- The nightly job deletes idempotency keys older than 24 hours.
- Cursor pagination on the statement (`?cursor=`, `next_cursor`); `offset` still works.
- `make seed`, `make recon`, `make corrupt` and `make perf`, with `docs/performance.md`.

## [0.3.0] - 2026-12-12

### Added
- `Idempotency-Key` on every `POST`: the key is claimed in the same transaction as the work,
  and retries replay the saved status and body. Refusals such as `INSUFFICIENT_FUNDS` are
  replayed too; crashes and lock timeouts leave the key free for a retry.

### Changed
- **Breaking:** a `POST` without a UUID `Idempotency-Key` is now rejected with 400.

## [0.2.0] - 2026-12-12

### Added
- The money path: top-up, wallet-to-wallet payment, withdrawal with a linked fee, and
  reversal, in READ COMMITTED transactions that lock accounts in ascending id order.
- Endpoints for users, wallets, transfers, balance, a paginated statement and admin reversal.
- A deliberately unsafe transfer (`LAB_MODE=1`, `scripts/break_it.py`) that shows lost updates.
- `docs/isolation.md`, generated from two live psql sessions, and `docs/concurrency.md`.
- Stampede test (100 concurrent payments, 20 runs) and locking tests.

### Known limitations
- Writes are not idempotent yet: retrying a `POST` can move money twice.

## [0.1.0] - 2026-12-12

### Added
- Double-entry schema: users, accounts (wallets and system accounts), transfers, ledger
  entries, status history and idempotency keys, with indexes for the real queries.
- Database-enforced invariants: non-negative wallet balances, balanced transfers checked at
  commit, an append-only ledger, a fixed transfer lifecycle and a tamper-proof audit trail.
- The `cash_in`, `cash_out` and `fee_revenue` system accounts.
- `docs/schema.md` with an ER diagram, and the schema design answers in the README.
- Project scaffold: FastAPI app with `/healthz`, a single error shape
  (`code`, `message`, `request_id`), and a psycopg 3 connection pool.
- Docker Compose stack: PostgreSQL 17, dbmate migrations, API, worker, Ollama.
- Database roles: `ledger_owner` runs migrations; `ledger_app` is the least-privileged application role.
- Requirements registry (`requirements.yaml`) and compliance checker that writes
  `docs/requirements-traceability.md`.
- CI: commit hygiene, lint, tests against Postgres, requirements compliance, and a compose smoke test.
