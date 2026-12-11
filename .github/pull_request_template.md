## What & why

## Requirements touched
<!-- IDs from requirements.yaml, e.g. R7, M2.stampede -->

## Checklist
- [ ] PR title and commits follow Conventional Commits
- [ ] Money stays `BIGINT` paise; no float anywhere
- [ ] Money-path SQL, transaction boundaries and locks stay explicit (ascending id order)
- [ ] No UPDATE/DELETE on `ledger_entries`; corrections use reversals
- [ ] New/changed migrations are new files with up and down sections
- [ ] New behaviour has tests tagged `@pytest.mark.req(...)`
- [ ] `make lint` and `make verify-requirements` pass
- [ ] CHANGELOG `Unreleased` updated
