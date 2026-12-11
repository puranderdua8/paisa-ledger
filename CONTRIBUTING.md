# Contributing

## Workflow
1. `make db && make hooks`
2. Make the change, with tests tagged `@pytest.mark.req("<ID>")` for the requirement it proves.
3. `make lint && make verify-requirements`
4. Commit using Conventional Commits.

## Commit messages
```
<type>(<optional scope>): <summary, imperative, <= 72 chars>

<optional body: why, not what>

<optional footer, e.g. BREAKING CHANGE: ...>
```
Types: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`, `revert`.
Scopes: `ledger`, `idempotency`, `recon`, `risk`, `llm`, `qa`, `api`, `db`, `worker`, `docs`, `ci`.

The commit-msg hook and CI reject non-conforming messages and `Co-Authored-By` / tool-attribution trailers.

## Releases
One minor version per milestone (`v0.1.0` … `v1.0.0`). To release:
1. Bump `version` in `pyproject.toml` and `__version__` in `app/__init__.py`.
2. Move `Unreleased` entries in `CHANGELOG.md` under the new version.
3. Raise `enforce_through` in `requirements.yaml`.
4. Commit `chore(release): vX.Y.Z`, then tag `vX.Y.Z`.

## Money-path rules
- Money is `BIGINT` paise. Never float.
- Transfer code shows every query, the transaction boundaries and the rows it locks. No ORM.
- Lock account rows in ascending `id` order.
- `ledger_entries` is append-only. Corrections are `reversal` transfers.
- Every POST requires an `Idempotency-Key`.

## Migrations
Only add new numbered files in `migrations/`. Never edit a migration that has been merged.
Each file needs `-- migrate:up` and `-- migrate:down` sections.
