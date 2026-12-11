# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Project scaffold: FastAPI app with `/healthz`, a single error shape
  (`code`, `message`, `request_id`), and a psycopg 3 connection pool.
- Docker Compose stack: PostgreSQL 17, dbmate migrations, API, worker, Ollama.
- Database roles: `ledger_owner` runs migrations; `ledger_app` is the least-privileged application role.
- Requirements registry (`requirements.yaml`) and compliance checker that writes
  `docs/requirements-traceability.md`.
- CI: commit hygiene, lint, tests against Postgres, requirements compliance, and a compose smoke test.
