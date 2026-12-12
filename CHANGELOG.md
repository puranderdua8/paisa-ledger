# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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
