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

## Development

```bash
make db                   # postgres + migrations (dev and test databases)
make test                 # pytest against paisa_test
make lint                 # ruff
make verify-requirements  # tests + requirements compliance report
make hooks                # pre-commit + commit-msg hooks
```

Requires Docker and [uv](https://docs.astral.sh/uv/). `make help` lists every target.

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
